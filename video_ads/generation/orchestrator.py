"""Generates and checks images, videos and voice for a campaign."""
from __future__ import annotations

import base64
import concurrent.futures
import re
import tempfile
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path

import requests

from video_ads.config import SETTINGS
from video_ads.content.claims import package_claims_qa
from video_ads.content.product_lock import build_product_lock, fingerprint_image
from video_ads.content.rules import items_with_minors
from video_ads.content.repair import generation_instruction, recommend_repair, repair_instruction
from video_ads.domain.campaign import campaign_id_for
from video_ads.files import safe_filename, sha256_bytes
from video_ads.generation.budget import Budget, BudgetExceeded
from video_ads.generation.run_state import RunStateStore
from video_ads.generation.voice import MAX_TEXT_FIXES, adjust_script, fit_voice
from video_ads.media.images import normalize_image_bytes
from video_ads.providers.http import HttpJsonClient
from video_ads.quality.technical import image_qa, video_qa
from video_ads.quality.visual import visual_contract
from video_ads.retry import PAID_ATTEMPTS, PAID_BASE_DELAY, idempotency_key, retry_call, safe_to_resend
from video_ads.storage.asset_registry import AssetRegistry, cache_id


def provider_output(result):
    return HttpJsonClient.extract_output(result)


def decode_output(value):
    """Bytes from a provider output: raw bytes, a data: URI, base64 text or a downloadable http(s) URL."""
    if not value:
        raise ValueError("Provider returned no output.")
    if isinstance(value, bytes):
        return value
    value = value.strip()
    if value.startswith("http://") or value.startswith("https://"):
        r = requests.get(value, timeout=180)
        r.raise_for_status()
        return r.content
    if value.startswith("data:"):
        value = value.split(",", 1)[1]
    compact = "".join(value.split())  # providers often wrap base64 in newlines, which validate=True rejects
    padded = compact + "=" * (-len(compact) % 4)
    try:
        if re.fullmatch(r"[A-Za-z0-9+/]*={0,2}", compact):
            return base64.b64decode(padded, validate=True)
        if re.fullmatch(r"[A-Za-z0-9_-]*={0,2}", compact):  # URL-safe alphabet
            return base64.urlsafe_b64decode(padded)
    except Exception:
        pass
    raise ValueError("Provider output is neither valid base64 nor a downloadable URL.")


def audio_extension(data: bytes) -> str:
    """File extension matching the real audio container (the provider may return wav/ogg/flac, not only mp3)."""
    head = data[:12]
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return ".wav"
    if head[:4] == b"OggS":
        return ".ogg"
    if head[:4] == b"fLaC":
        return ".flac"
    if head[:4] == b"\x1aE\xdf\xa3":
        return ".webm"
    return ".mp3"


def _target_ad_seconds(campaign):
    if not campaign.ads:
        return 10.0
    clip_count = 1 + len(campaign.ads[0].body_ids)
    return clip_count * SETTINGS.duration / SETTINGS.speed


def _run_parallel(fn, items, workers):
    """Run fn(item) -> (key, value) in threads. On the first failure the pending work is cancelled."""
    results = {}
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        futures = [ex.submit(fn, it) for it in items]
        for fut in concurrent.futures.as_completed(futures):
            key, value = fut.result()
            results[key] = value
    except BaseException:
        ex.shutdown(wait=True, cancel_futures=True)
        raise
    ex.shutdown(wait=True)
    return results


def _cached(registry, asset_id, key):
    """Record of an approved asset generated with the same inputs, else None (does not read the file)."""
    for record_id in (cache_id(asset_id, key), asset_id):  # the plain id is the layout of earlier versions
        rec = registry.get(record_id)
        if (rec and rec.get("status") in ("approved", "review") and  # "review": paid, waiting for a person
                (rec.get("meta") or {}).get("idempotency_key") == key
                and Path(rec.get("path", "")).is_file()):
            return rec
    return None


def _reusable(registry, asset_id, key):
    """(bytes, record) of a cached asset whose file is intact, else None."""
    rec = _cached(registry, asset_id, key)
    if not rec:
        return None
    data = Path(rec["path"]).read_bytes()
    return (data, rec) if sha256_bytes(data) == rec.get("sha256") else None


def _lock_for(product, product_image):
    product = product or {}
    fingerprint = fingerprint_image(product_image["data"])
    return build_product_lock(product.get("title", ""), product.get("url", ""), fingerprint["sha256"])


def _image_key(lock, item_id, guarded, model):
    return idempotency_key("image", lock["source_sha256"], item_id, guarded, model)


def _video_key(lock, item_id, guarded, image_sha, model):
    fit = ("pad",) if SETTINGS.video_fit == "pad" else ()  # the default keeps the keys of earlier versions
    return idempotency_key("video", lock["source_sha256"], item_id, guarded, image_sha, model, *fit)


def _voice_key(script_id, text, voice_sha, model):
    return idempotency_key("tts", script_id, text, voice_sha, SETTINGS.tts_generation_speed, model)


def estimate_generation(package, product, product_image, voice_reference, nano, omni, tts, stage="all"):
    """How many provider calls a run would make now (repairs and text adjustments not included)."""
    lock = _lock_for(product, product_image)
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    voice_sha = sha256_bytes(voice_reference["data"])
    counts = {"image": 0, "video": 0, "tts": 0}
    for script in package["tts_scripts"]:
        key = _voice_key(script["id"], script["script"], voice_sha, getattr(tts, "model", ""))
        counts["tts"] += _cached(registry, script["id"], key) is None
    for item in package["hooks"] + package["body_pool"]:
        iid = item["id"]
        guarded = generation_instruction(item["image_prompt"], lock)
        image = _cached(registry, iid, _image_key(lock, iid, guarded, getattr(nano, "model", "")))
        counts["image"] += image is None
        if stage != "all":
            continue
        if image is not None:
            guarded = generation_instruction(item["video_prompt"], lock)
            key = _video_key(lock, iid, guarded, image["sha256"], getattr(omni, "model", ""))
            if _cached(registry, iid + "_video", key):
                continue
        counts["video"] += 1
    return counts


def _set_status(asset_id, key, status, **extra):
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    for record_id in (cache_id(asset_id, key), asset_id):
        rec = registry.get(record_id)
        if rec and (rec.get("meta") or {}).get("idempotency_key") == key:
            registry.register(asset_id=record_id, kind=rec.get("kind", ""), prompt=rec.get("prompt", ""),
                              provider=rec.get("provider", ""), model=rec.get("model", ""), status=status,
                              meta={**(rec.get("meta") or {}), **extra})


def reject_image(generated, item_id):
    """Forget a start frame the user does not like, so that the next run generates a new one."""
    _set_status(item_id, generated["images"][item_id]["idempotency_key"], "rejected")


def _refresh_review(generated):
    videos = generated["videos"]
    generated["needs_review"] = sorted(i for i, v in videos.items() if v.get("needs_review"))
    generated["qa"]["pass"] = bool(videos) and not generated.get("failed") and not any(
        v.get("needs_review") or v.get("rejected") for v in videos.values())


def accept_video(generated, item_id):
    """A person watched the clip and wants to use it."""
    item = generated["videos"][item_id]
    _set_status(item_id + "_video", item["idempotency_key"], "approved", accepted=True)
    item.pop("needs_review", None)
    if item_id + "_video" in generated.get("registry", {}):
        generated["registry"][item_id + "_video"]["status"] = "approved"
    _refresh_review(generated)


def reject_video(generated, item_id):
    """Redo only this clip on the next run; its start frame stays."""
    item = generated["videos"][item_id]
    _set_status(item_id + "_video", item["idempotency_key"], "rejected")
    item["rejected"] = True
    item.pop("needs_review", None)
    _refresh_review(generated)


_busy: set[str] = set()
_busy_lock = threading.Lock()


@contextmanager
def product_busy(image_bytes):
    """Two browser tabs must not pay for the same product at the same time."""
    key = sha256_bytes(image_bytes)
    with _busy_lock:
        if key in _busy:
            raise RuntimeError("Pentru acest produs ruleaza deja o generare (alta fereastra?). Asteapta sa termine.")
        _busy.add(key)
    try:
        yield
    finally:
        with _busy_lock:
            _busy.discard(key)


def _affects_everything(error) -> bool:
    """A wrong key, no credit or the budget: trying the other items would only repeat the failure."""
    return isinstance(error, BudgetExceeded) or getattr(error, "status_code", None) in (401, 402, 403)


def _unverified(entry) -> str:
    """Why the product identity of a clip was not checked, although a vision model is configured."""
    configured = SETTINGS.openai_api_key or (SETTINGS.gemini_api_key and SETTINGS.gemini_vision_model)
    semantic = ((entry or {}).get("visual") or {}).get("semantic") or {}
    return str(semantic.get("note", ""))[:300] if configured and semantic.get("available") is False else ""


def _refuse_new_media_with_minors(package, product, product_image, nano, omni, stage):
    """Stop before paying if something that still has to be generated shows a minor. Cached media is fine."""
    flagged = [] if SETTINGS.allow_minors else items_with_minors(package)
    if not flagged:
        return
    lock = _lock_for(product, product_image)
    registry = AssetRegistry(SETTINGS.asset_registry_path)

    def missing(item):
        iid = item["id"]
        image = _cached(registry, iid, _image_key(lock, iid, generation_instruction(item["image_prompt"], lock),
                                                  getattr(nano, "model", "")))
        if image is None or stage != "all":
            return image is None
        key = _video_key(lock, iid, generation_instruction(item["video_prompt"], lock), image["sha256"],
                         getattr(omni, "model", ""))
        return _cached(registry, iid + "_video", key) is None

    blocked = [x["id"] for x in package["hooks"] + package["body_pool"] if x["id"] in flagged and missing(x)]
    if blocked:
        raise ValueError(f"Elementele {', '.join(blocked)} arata minori, pe care Gemini nu ii accepta in SEE "
                         "(inclusiv Romania). Regenereaza-le sau pune ALLOW_MINORS=true in .env.")


def generate_media(package, product, product_image, voice_reference, campaign, nano, omni, tts, max_video_repairs=2,
                   stage="all", budget=None, progress=None):
    """Voice first (cheap, and it fails early), then start frames, then videos.

    `stage="preview"` stops before the videos so the frames can be reviewed. Scripts whose voice cannot fit
    the ad are adjusted: `package` and `campaign` are updated in place and listed in `script_changes`.
    Clips that still fail QA after the repairs are kept and listed in `needs_review`. An item the provider
    refuses is listed in `failed` and the others carry on. `progress(item_id, state)` is called from threads.
    """
    with product_busy(product_image["data"]):
        _refuse_new_media_with_minors(package, product, product_image, nano, omni, stage)
        return _generate_media(package, product, product_image, voice_reference, campaign, nano, omni, tts,
                               max_video_repairs, stage, budget, progress or (lambda item_id, state: None))


def _generate_media(package, product, product_image, voice_reference, campaign, nano, omni, tts, max_video_repairs,
                    stage, budget, report):
    claims = package_claims_qa(package, product)
    if not claims["pass"]:
        raise ValueError("Unsupported TTS claims: " + "; ".join(claims["issues"]))

    product = product or {}
    lock = _lock_for(product, product_image)
    budget = budget or Budget.from_settings(lock["source_sha256"] + "|" + product.get("url", ""))
    if budget.limit > 0:
        counts = estimate_generation(package, product, product_image, voice_reference, nano, omni, tts, stage)
        cost = budget.estimate(images=counts["image"], videos=counts["video"], tts=counts["tts"])
        if not budget.can_run(cost):
            raise RuntimeError(f"Estimated cost {cost:g} exceeds the budget limit {budget.limit:g} "
                               f"({budget.spent:g} already spent on this product); nothing was generated.")
    generated = {"images": {}, "videos": {}, "audio": {}, "qa": {}, "product_lock": lock, "claims_qa": claims,
                 "run_id": uuid.uuid4().hex, "reused": [], "campaign_id": campaign.id, "script_changes": {},
                 "failed": {}}
    run_id = generated["run_id"]
    state = RunStateStore()
    state.set(run_id, campaign.id, "PRODUCT_LOCK")
    strict_visual = SETTINGS.strict_visual
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    records = {}  # asset id -> registry record used by THIS run
    workers = SETTINGS.max_parallel_jobs
    speed_left = SETTINGS.assembly_audio_speed  # speed-up the TTS still needs at assembly
    voice_sha = sha256_bytes(voice_reference["data"])
    target_seconds = _target_ad_seconds(campaign)

    stop = threading.Event()  # set by an error that affects everything

    def paid(item_id, kind, call):
        if stop.is_set():
            raise RuntimeError("oprit dupa o eroare care afecteaza tot")
        budget.charge_call(kind)  # once: a resend only happens when the previous attempt was not processed

        def attempt():
            if stop.is_set():
                raise RuntimeError("oprit dupa o eroare care afecteaza tot")
            return call()

        def waiting(number, error, delay):
            report(item_id, f"limita de rata: reincerc in {delay:.0f} s")

        return retry_call(attempt, attempts=PAID_ATTEMPTS, base_delay=PAID_BASE_DELAY, should_retry=safe_to_resend,
                          on_retry=waiting)

    def isolated(work, item):
        """Run one item; keep its error instead of throwing away the work on all the others."""
        item_id = item["id"]
        try:
            return work(item)
        except Exception as e:
            if _affects_everything(e):
                stop.set()
                report(item_id, f"esuat: {e}")
                raise
            report(item_id, f"esuat: {str(e)[:200]}")
            return item_id, {"error": e}

    def collect(results):
        """Split the results of one stage into good ones and failures (recorded in `failed`)."""
        good = {i: v for i, v in results.items() if "error" not in v}
        errors = {i: v["error"] for i, v in results.items() if "error" in v}
        generated["failed"].update({i: str(e)[:300] for i, e in errors.items()})
        if results and not good:  # nothing worked: that is an error of the run, not of an item
            item_id, error = sorted(errors.items())[0]
            error.args = (f"{item_id}: {error}",)
            raise error
        return good

    try:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            source_img = td / safe_filename(product_image["name"])
            source_img.write_bytes(product_image["data"])
            source_audio = td / safe_filename(voice_reference["name"])
            source_audio.write_bytes(voice_reference["data"])
            items = package["hooks"] + package["body_pool"]

            # ---------------------------------------------------------------- voice
            state.set(run_id, campaign.id, "TTS_GENERATION")

            def _voice(script):
                sid, text = script["id"], script["script"]
                for fix in range(MAX_TEXT_FIXES + 1):
                    key = _voice_key(sid, text, voice_sha, getattr(tts, "model", ""))
                    hit = _reusable(registry, sid, key)
                    if hit:
                        data = hit[0]
                    else:
                        report(sid, "voice-over: se genereaza")
                        result = paid(sid, "tts", lambda: tts.generate_voice(text, str(source_audio)))
                        data = decode_output(provider_output(result))
                    data, ext, aq = fit_voice(data, audio_extension(data), target_seconds, speed_left, td, sid)
                    if aq["pass"]:
                        break
                    changed = adjust_script(text, aq["final_seconds"] < aq["allowed"][0])
                    if fix == MAX_TEXT_FIXES or not changed:
                        raise RuntimeError(f"{sid}: generated TTS duration does not fit the ad: {aq}")
                    text = changed
                if hit:
                    records[sid] = hit[1]
                    generated["reused"].append(sid)
                else:
                    records[sid] = registry.register(
                        asset_id=cache_id(sid, key), kind="audio", data=data, prompt=text,
                        provider=type(tts).__name__, model=getattr(tts, "model", ""), status="approved", qa=aq,
                        meta={"extension": ext.lstrip("."), "idempotency_key": key})
                report(sid, "Completed")
                return sid, {"data": data, "name": f"{sid}{ext}", "sha256": sha256_bytes(data), "qa": aq,
                             "script": text}

            def _gen_tts(script):
                try:
                    return _voice(script)
                except Exception as e:  # collected, so that the other (paid) voices are still recorded
                    if _affects_everything(e):
                        stop.set()
                    report(script["id"], f"esuat: {str(e)[:200]}")
                    return script["id"], {"error": e}

            results = _run_parallel(_gen_tts, package["tts_scripts"], workers)
            generated["audio"] = {sid: item for sid, item in results.items() if "error" not in item}
            failed = [item["error"] for item in results.values() if "error" in item]

            for script in package["tts_scripts"]:
                new = generated["audio"].get(script["id"], {}).get("script", script["script"])
                if new != script["script"]:
                    generated["script_changes"][script["id"]] = {"old": script["script"], "new": new}
            if generated["script_changes"]:
                for name in ("tts_scripts", "scripts"):
                    for script in package.get(name, []):
                        change = generated["script_changes"].get(script["id"])
                        if change:
                            script["script"] = change["new"]
                campaign.scripts = package["tts_scripts"]
                campaign.id = generated["campaign_id"] = campaign_id_for(package)
            if failed:
                raise next((e for e in failed if _affects_everything(e)), failed[0])

            # ---------------------------------------------------------------- images
            state.set(run_id, campaign.id, "IMAGE_GENERATION")

            def _gen_img(item):
                iid = item["id"]
                guarded = generation_instruction(item["image_prompt"], lock)
                key = _image_key(lock, iid, guarded, getattr(nano, "model", ""))
                hit = _reusable(registry, iid, key)
                if hit:
                    data = hit[0]
                else:
                    report(iid, "imagine: se genereaza")
                    result = paid(iid, "image", lambda: nano.generate_image(guarded, str(source_img)))
                    data = normalize_image_bytes(decode_output(provider_output(result)))
                ip = td / f"{iid}.jpg"
                ip.write_bytes(data)
                iq = image_qa(str(ip))
                if not iq["pass"]:
                    raise RuntimeError(f"{iid}: generated start frame failed exact image QA: {iq}")
                if hit:
                    records[iid] = hit[1]
                    generated["reused"].append(iid)
                else:
                    records[iid] = registry.register(
                        asset_id=cache_id(iid, key), kind="image", data=data, prompt=guarded,
                        provider=type(nano).__name__, model=getattr(nano, "model", ""), status="approved", qa=iq,
                        meta={"extension": "jpg", "product_lock": lock["source_sha256"], "idempotency_key": key})
                return iid, {"data": data, "name": f"{iid}.jpg", "sha256": sha256_bytes(data), "qa": iq,
                             "idempotency_key": key}

            for item in items:
                report(item["id"], "in coada")

            def _image(item):
                result = isolated(_gen_img, item)
                if "error" not in result[1]:
                    report(item["id"], "Completed" if stage != "all" else "imagine Completed")
                return result

            generated["images"] = collect(_run_parallel(_image, items, workers))
            state.set(run_id, campaign.id, "IMAGE_QA")

            # ---------------------------------------------------------------- videos
            def _gen_vid(item):
                iid = item["id"]
                image_data = generated["images"][iid]["data"]
                guarded = generation_instruction(item["video_prompt"], lock)
                key = _video_key(lock, iid, guarded, generated["images"][iid]["sha256"], getattr(omni, "model", ""))
                hit = _reusable(registry, iid + "_video", key)
                if hit:
                    data, rec = hit
                    vp = td / f"{iid}_reused.mp4"
                    vp.write_bytes(data)
                    tq = video_qa(str(vp), expected_duration=SETTINGS.duration, require_audio=False)
                    # a clip a person accepted, or still has to see, is never replaced (and paid) by itself
                    decided_by_person = rec.get("status") == "review" or (rec.get("meta") or {}).get("accepted")
                    if tq.get("pass") or decided_by_person:  # otherwise QA passed when it was registered
                        records[iid + "_video"] = rec
                        generated["reused"].append(iid + "_video")
                        item = {"data": data, "name": f"{iid}.mp4", "sha256": sha256_bytes(data),
                                "qa_history": [{"attempt": 0, "reused": True, "technical": tq}],
                                "interaction_id": None, "idempotency_key": key}
                        if rec.get("status") == "review":
                            item["needs_review"] = (rec.get("qa") or {}).get("issues") or ["Needs review"]
                        if _unverified(rec.get("qa")):
                            item["unverified"] = _unverified(rec.get("qa"))
                        return iid, item
                previous_id, history, last_data, reason, issues = None, [], None, None, []
                for attempt in range(max_video_repairs + 1):
                    prompt = guarded if attempt == 0 else repair_instruction(reason, lock, item["video_prompt"])
                    report(iid, "clip: se genereaza" if attempt == 0 else f"clip: reparare {attempt}/{max_video_repairs}")
                    try:
                        result = paid(iid, "video", lambda: omni.generate_video(
                            image_data, prompt, package["negative_prompt"],
                            previous_interaction_id=previous_id, repair_reason=reason))
                        data = decode_output(provider_output(result))
                    except Exception as e:
                        if last_data is None:
                            raise
                        # budget or provider failure during a repair: the earlier clip is paid, keep it
                        issues = list(history[-1]["visual"].get("issues", [])) + [f"repararea a esuat: {e}"]
                        history[-1]["issues"] = issues
                        break
                    previous_id = result.get("interaction_id") if isinstance(result, dict) else None
                    vp = td / f"{iid}_attempt{attempt + 1}.mp4"
                    vp.write_bytes(data)
                    tq = video_qa(str(vp), expected_duration=SETTINGS.duration, require_audio=False)
                    report(iid, "clip: verificare")
                    vq = visual_contract(str(vp), reference_image_bytes=product_image["data"], strict=strict_visual)
                    reasons = recommend_repair(tq, vq)
                    passed = tq.get("pass", False) and vq.get("pass", False)
                    history.append({"attempt": attempt + 1, "technical": tq, "visual": vq, "repair_reasons": reasons})
                    last_data = data
                    if passed:
                        break
                    # keep what was paid for and let a person decide
                    if attempt >= max_video_repairs or (vq.get("checker_failed") and tq.get("pass")):
                        issues = list(vq.get("issues", [])) + ([] if tq.get("pass") else ["format sau durata gresite"])
                        history[-1]["issues"] = issues = issues or ["controlul automat nu a trecut"]
                        break
                    reason = reasons[0] if reasons else "FAIL_MULTI_SHOT"
                # its own id: a video record must not overwrite the image record of the same item
                records[iid + "_video"] = registry.register(
                    asset_id=cache_id(iid + "_video", key), kind="video", data=last_data, prompt=guarded,
                    provider=type(omni).__name__, model=getattr(omni, "model", ""), status="review" if issues else "approved",
                    qa=history[-1], meta={"extension": "mp4", "product_lock": lock["source_sha256"],
                                          "idempotency_key": key, "item": iid})
                item = {"data": last_data, "name": f"{iid}.mp4", "sha256": sha256_bytes(last_data),
                        "qa_history": history, "interaction_id": previous_id, "idempotency_key": key}
                if issues:
                    item["needs_review"] = issues
                if _unverified(history[-1]):
                    item["unverified"] = _unverified(history[-1])
                return iid, item

            if stage == "all":
                state.set(run_id, campaign.id, "VIDEO_GENERATION")
                def _video(item):
                    result = isolated(_gen_vid, item)
                    if "error" not in result[1]:
                        report(item["id"], "Completed")
                    return result

                with_frame = [item for item in items if item["id"] in generated["images"]]
                generated["videos"] = collect(_run_parallel(_video, with_frame, workers))

        if stage == "all":
            state.set(run_id, campaign.id, "MASTER_QA")
    except BaseException as e:
        state.set(run_id, campaign.id, "FAILED", error=f"{type(e).__name__}: {e}")
        raise

    generated["registry"] = records
    _refresh_review(generated)
    generated["qa"]["target_ad_seconds"] = target_seconds
    generated["qa"]["tts_speed_at_assembly"] = speed_left
    return generated
