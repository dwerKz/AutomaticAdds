"""The generation workflow. Fake providers only: no paid API calls."""
import base64
import io
import subprocess
import types
from pathlib import Path

import pytest
from PIL import Image

from video_ads.config import SETTINGS
from video_ads.content.fallback_templates import build_fallback_package
from video_ads.domain.campaign import campaign_id_for, make_campaign
from video_ads.media.probe import ffmpeg_exe, media_duration

PRODUCT = {"title": "Blender portabil MixGo", "url": "https://x.ro",
           "description": "Blender portabil cu incarcare USB, pentru smoothie acasa sau la birou"}


def _ff(*args):
    subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")
    _ff("-f", "lavfi", "-i", "testsrc2=size=1080x1350:rate=30", "-t", "5", "-pix_fmt", "yuv420p", str(d / "c.mp4"))
    for name, seconds in (("good", 16), ("close", 13.6), ("short", 4)):
        _ff("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000", "-t", str(seconds), str(d / f"{name}.wav"))
    _ff("-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000:duration=2", "-f", "lavfi", "-i",
        "anullsrc=r=24000:cl=mono:d=1", "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=24000:duration=2",
        "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1", str(d / "gap.wav"))
    return d


@pytest.fixture(autouse=True)
def isolated_registry(monkeypatch, tmp_path):
    monkeypatch.setattr(SETTINGS, "asset_registry_path", str(tmp_path / "assets"))
    monkeypatch.setitem(SETTINGS.__dict__, "project_files_path", str(tmp_path / "inputs"))


def _png(colour=(30, 120, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (900, 900), colour).save(buf, "PNG")
    return buf.getvalue()


def _inputs():
    return {"name": "p.png", "data": _png()}, {"name": "r.wav", "data": b"reference"}


class Fakes:
    """Providers that count calls; `voices` is the list of audio files returned in order (last one repeats)."""

    def __init__(self, clips, voices=("good",)):
        self.calls = {"img": 0, "vid": 0, "tts": 0}
        outer, queue = self, list(voices)

        class Images:
            model = "img"

            def generate_image(self, *a, **k):
                outer.calls["img"] += 1
                return {"base64": base64.b64encode(_png()).decode()}

        class Videos:
            model = "vid"

            def generate_video(self, *a, **k):
                outer.calls["vid"] += 1
                return {"base64": base64.b64encode((clips / "c.mp4").read_bytes()).decode()}

        class Voices:
            model = "tts"

            def generate_voice(self, *a, **k):
                outer.calls["tts"] += 1
                name = queue.pop(0) if len(queue) > 1 else queue[0]
                return {"base64": base64.b64encode((clips / f"{name}.wav").read_bytes()).decode()}

        self.all = (Images(), Videos(), Voices())


def _run(clips, fakes=None, n=1, product=PRODUCT, package=None, **kwargs):
    from video_ads.generation.orchestrator import generate_media

    fakes = fakes or Fakes(clips)
    package = package or build_fallback_package(product, [], n)
    campaign = make_campaign(package, product)
    image, voice = _inputs()
    out = generate_media(package, product, image, voice, campaign, *fakes.all, **kwargs)
    return out, fakes, package, campaign


def test_openai_prompt_names_every_field_the_validator_needs():
    from video_ads.content.generator import _SYSTEM_PROMPT

    for name in ("hooks", "body_pool", "negative_prompt", "tts_scripts", "image_prompt", "video_prompt",
                 "script", "marketing_angle", "type", "close-up"):
        assert name in _SYSTEM_PROMPT, name


@pytest.mark.parametrize("n", [1, 2, 3, 4, 6, 10, 20])
def test_every_body_frame_is_used_in_every_remix(n):
    package = build_fallback_package(PRODUCT, [], n)
    ids = {b["id"] for b in package["body_pool"]}
    for remix in range(3):
        ads = make_campaign(package, PRODUCT, remix=remix).ads
        assert {b for a in ads for b in a.body_ids} == ids
        assert all(len(set(a.body_ids)) == len(a.body_ids) for a in ads)


def test_remix_changes_the_pairs():
    package = build_fallback_package(PRODUCT, [], 4)
    pairs = lambda r: [a.body_ids for a in make_campaign(package, PRODUCT, remix=r).ads]
    assert pairs(0) != pairs(1)


def test_a_package_with_a_larger_body_pool_still_validates():
    from video_ads.content.rules import expected_bodies, validate_package

    package = build_fallback_package(PRODUCT, [], 4)
    extra = dict(package["body_pool"][0], id="BODY_09", video_prompt="another single action")
    package["body_pool"].append(extra)
    validate_package(package, 4)
    assert expected_bodies(package, 4) == 9


@pytest.mark.parametrize("description", [PRODUCT["description"], "", "cuvant " * 40,
                                         "Aspirator compact, cu filtru lavabil."])
def test_fallback_scripts_never_cut_a_clause_and_fit_the_voice_window(description):
    scripts = build_fallback_package(dict(PRODUCT, description=description), [], 20)["tts_scripts"]
    for s in scripts:
        assert "cu incarcare." not in s["script"]
        assert "cuvant" not in s["script"]  # a 40 word run without punctuation is left out, not truncated
        assert 33 <= len(s["script"].split()) <= 37, s["script"]


def test_approval_is_bound_to_what_was_reviewed():
    from video_ads.storage.approvals import ApprovalStore

    store = ApprovalStore(scope="bound")
    store.set("AD_01", "approved", note="media-1")
    assert store.is_approved("AD_01", "media-1")
    assert not store.is_approved("AD_01", "media-2") and not store.is_approved("AD_01", None)


def test_fingerprint_requires_an_assembled_master_once_media_exists():
    from video_ads.ui.session import approval_fingerprint

    ss = types.SimpleNamespace(media={}, final_videos={}, final_video=None, final_campaign_id=None)
    assert approval_fingerprint(ss, "c1", "AD_01") == "text"
    ss.media = {"generated": {"videos": {"HOOK_01": {}}}}
    assert approval_fingerprint(ss, "c1", "AD_01") is None
    ss.final_videos, ss.final_campaign_id = {"AD_01": {"fingerprint": "abc"}}, "c1"
    assert approval_fingerprint(ss, "c1", "AD_01") == "abc"
    assert approval_fingerprint(ss, "other", "AD_01") is None


def test_slightly_short_voice_is_time_stretched_without_another_call(clips):
    out, fakes, *_ = _run(clips, Fakes(clips, voices=("close",)))
    assert fakes.calls["tts"] == 1 and not out["script_changes"]
    assert out["audio"]["TTS_01"]["qa"]["pass"]


def test_script_is_adjusted_when_the_voice_is_far_too_short(clips):
    out, fakes, package, campaign = _run(clips, Fakes(clips, voices=("short", "good")))
    change = out["script_changes"]["TTS_01"]
    assert len(change["new"].split()) > len(change["old"].split())
    assert package["tts_scripts"][0]["script"] == package["scripts"][0]["script"] == change["new"]
    assert campaign.id == campaign_id_for(package) == out["campaign_id"]


def test_voice_that_never_fits_fails_before_any_image_or_video_is_paid(clips):
    fakes = Fakes(clips, voices=("short",))
    with pytest.raises(RuntimeError, match="duration does not fit"):
        _run(clips, fakes)
    assert fakes.calls["img"] == 0 and fakes.calls["vid"] == 0 and fakes.calls["tts"] == 3


def test_preview_stage_stops_before_video_and_is_not_paid_twice(clips):
    preview, fakes, package, _ = _run(clips, stage="preview")
    assert preview["images"] and preview["audio"] and not preview["videos"] and fakes.calls["vid"] == 0
    fakes.calls.update(img=0, vid=0, tts=0)
    full, *_ = _run(clips, fakes, package=package)
    assert full["videos"] and fakes.calls == {"img": 0, "vid": len(full["videos"]), "tts": 0}


def test_rejected_image_is_the_only_one_regenerated(clips):
    from video_ads.generation.orchestrator import reject_image

    preview, fakes, package, _ = _run(clips, stage="preview")
    reject_image(preview, "HOOK_01")
    fakes.calls.update(img=0, vid=0, tts=0)
    _run(clips, fakes, package=package, stage="preview")
    assert fakes.calls == {"img": 1, "vid": 0, "tts": 0}


def test_estimate_counts_only_what_is_not_cached(clips):
    from video_ads.generation.orchestrator import estimate_generation

    package = build_fallback_package(PRODUCT, [], 1)
    fakes = Fakes(clips)
    image, voice = _inputs()
    args = (package, PRODUCT, image, voice, *fakes.all)
    assert estimate_generation(*args) == {"image": 3, "video": 3, "tts": 1}
    _run(clips, fakes, package=package)
    assert estimate_generation(*args) == {"image": 0, "video": 0, "tts": 0}


def test_budget_limit_stops_spending(clips):
    from video_ads.generation.budget import Budget

    fakes = Fakes(clips)
    budget = Budget(limit=2.5, image_unit=1.0, video_unit=5.0, tts_unit=0.5)
    with pytest.raises(RuntimeError, match="budget"):
        _run(clips, fakes, budget=budget)
    assert fakes.calls["vid"] == 0 and budget.spent <= 2.5


def test_another_campaign_does_not_overwrite_the_cache(clips):
    package = build_fallback_package(PRODUCT, [], 1)
    _, fakes, *_ = _run(clips, package=package)
    _run(clips, product=dict(PRODUCT, title="Alt produs"))
    fakes.calls.update(img=0, vid=0, tts=0)
    _run(clips, fakes, package=package)
    assert fakes.calls == {"img": 0, "vid": 0, "tts": 0}


def test_cache_entries_with_plain_ids_are_still_reused(clips):
    from video_ads.storage.asset_registry import AssetRegistry

    out, fakes, package, _ = _run(clips)
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    registry.data = {key.split("--")[0]: rec for key, rec in registry.data.items()}  # plain ids, the other supported layout
    registry.flush()
    fakes.calls.update(img=0, vid=0, tts=0)
    _run(clips, fakes, package=package)
    assert fakes.calls == {"img": 0, "vid": 0, "tts": 0}


def test_batch_sends_the_product_photo_and_imports_the_images(clips):
    from video_ads.generation.batch import refresh_batch_jobs, submit_image_batch
    from video_ads.storage.database import load_jobs

    package = build_fallback_package(PRODUCT, [], 1)
    sent = []

    class Client:
        model = "img"

        def create_inline(self, requests):
            sent.extend(requests)
            return {"name": "batches/1"}

        def get(self, name):
            assert name == "batches/1"
            part = {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(_png()).decode()}}
            items = [{"metadata": r["metadata"], "response": {"candidates": [{"content": {"parts": [part]}}]}}
                     for r in sent]
            return {"metadata": {"state": "BATCH_STATE_SUCCEEDED"},
                    "response": {"inlinedResponses": {"inlinedResponses": items}}}

    image, _ = _inputs()
    submit_image_batch("batch-user", package, PRODUCT, image, Client())
    parts = sent[0]["request"]["contents"][0]["parts"]
    assert parts[0]["inlineData"]["data"] and "PRODUCT" in parts[1]["text"].upper()
    assert refresh_batch_jobs("batch-user", Client()) == 1
    assert load_jobs("batch-user")[0][2] == "succeeded"
    fakes = Fakes(clips)
    _run(clips, fakes, package=package, stage="preview")
    assert fakes.calls["img"] == 0


def test_gemini_video_prompt_keeps_the_product_inside_the_crop(monkeypatch):
    from video_ads.providers import gemini

    seen = {}
    monkeypatch.setattr(SETTINGS, "gemini_api_key", "k")
    monkeypatch.setattr(gemini, "_post_interaction", lambda key, payload, **k: seen.update(payload) or {
        "output_video": {"data": base64.b64encode(b"x").decode()}})
    monkeypatch.setattr(gemini, "_normalize_video", lambda data: data)
    gemini.GeminiVideoClient().generate_video(b"img", "do one thing")
    assert "4:5" in seen["input"][1]["text"] and "central" in seen["input"][1]["text"]


def test_captions_follow_the_speech_and_skip_the_pause(clips):
    from video_ads.media.captions import caption_cues, speech_intervals

    intervals = speech_intervals(clips / "gap.wav")
    assert len(intervals) == 2 and abs(intervals[1][0] - 3.0) < 0.2
    cues = caption_cues("unu doi trei patru cinci șase șapte opt", intervals)
    assert " ".join(c[2] for c in cues) == "unu doi trei patru cinci șase șapte opt"
    assert not any(a < 2.5 < b for a, b, _ in cues)


def test_caption_font_has_romanian_letters():
    from PIL import ImageFont

    from video_ads.media.captions import FONT_PATH

    font = ImageFont.truetype(str(FONT_PATH), 60)
    missing = bytes(font.getmask("\uffff"))
    for letter in "ăâîșțĂÂÎȘȚ":
        assert bytes(font.getmask(letter)) != missing, letter


def test_captions_are_burned_into_the_master(clips):
    from video_ads.generation.assembly import assemble_generated_ads

    out, _, _, campaign = _run(clips)
    frames = {}
    for burn in (False, True):
        master = assemble_generated_ads(out, campaign, burn_subtitles=burn)["AD_01"]
        path = Path(SETTINGS.asset_registry_path) / f"{burn}.mp4"
        path.write_bytes(master["data"])
        png = path.with_suffix(".png")
        _ff("-ss", "1", "-i", str(path), "-frames:v", "1", str(png))
        frames[burn] = (Image.open(png).convert("L"), master["fingerprint"])
        assert abs(media_duration(path) - 10.0) < 0.4
    from PIL import ImageChops

    lower = ImageChops.difference(frames[False][0], frames[True][0]).crop((0, 850, 1080, 1200))
    assert lower.point(lambda v: 255 if v > 80 else 0).getbbox()
    assert frames[False][1] != frames[True][1]


def test_saved_project_brings_back_package_and_inputs():
    from video_ads.storage.project_files import restore_project, snapshot_project

    package = build_fallback_package(PRODUCT, [], 1)
    image, voice = _inputs()
    payload = snapshot_project(PRODUCT, package, ["trend"], {"product_image": image, "voice_reference": voice})
    restored = restore_project(payload)
    assert restored["package"] == package and restored["trends"] == ["trend"]
    assert restored["media"]["product_image"] == image and restored["media"]["voice_reference"] == voice


def test_login_locks_after_repeated_failures(monkeypatch):
    from video_ads.storage import database

    with database.db() as c:
        c.execute("INSERT OR REPLACE INTO users VALUES(?,?,?)", ("locky", database.password_hash("right"), "admin"))
    for _ in range(database.MAX_LOGIN_FAILURES):
        assert not database.authenticate("locky", "wrong")
    assert not database.authenticate("locky", "right") and database.seconds_locked("locky") > 0
    later = database.time.time() + database.LOCK_SECONDS + 1
    monkeypatch.setattr(database.time, "time", lambda: later)
    assert database.authenticate("locky", "right")


def test_requirements_are_pinned_and_ci_runs_the_tests():
    root = Path(__file__).resolve().parent.parent
    lines = [x for x in (root / "requirements.txt").read_text().splitlines() if x and not x.startswith("#")]
    assert lines and all("==" in x for x in lines)
    assert "pytest" in (root / ".github" / "workflows" / "tests.yml").read_text()
