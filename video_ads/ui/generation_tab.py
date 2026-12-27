"""Step 2: voices and frames first, then the clips, with a chance to redo any of them."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from video_ads.config import SETTINGS
from video_ads.content.generator import retired_model_warning
from video_ads.files import sha256_bytes
from video_ads.generation.batch import waiting_in_batch
from video_ads.generation.budget import Budget, reset_spent, spent_for
from video_ads.generation.orchestrator import (
    accept_video,
    estimate_generation,
    generate_media,
    reject_image,
    reject_video,
)
from video_ads.domain.campaign import campaign_id_for
from video_ads.generation import jobs
from video_ads.providers.clients import (
    ImageProvider,
    VideoProvider,
    voice_provider,
    media_providers_configured,
)
from video_ads.storage.audit_log import log_event
from video_ads.storage.database import save_draft
from video_ads.storage.project_files import snapshot_project
from video_ads.ui.session import audit, clear_assembled, ensure_campaign
from video_ads.ui.theme import chip, go, header, next_step, nice, nice_state


def auto_generate_media(stage="all") -> jobs.Job:
    """Check the settings and start the generation in the background."""
    ss = st.session_state
    if not ss.package:
        raise ValueError("Generate the package first.")
    product_image = ss.media.get("product_image")
    voice = ss.media.get("voice_reference")
    if not product_image or not voice:
        raise ValueError("The product photo and voice reference are required (attach them in the Product step).")
    status = media_providers_configured()
    missing = []
    if not status["image"]:
        missing.append("GEMINI_API_KEY or NANO_BANANA_API_URL (images)")
    if not status["video"]:
        missing.append("GEMINI_API_KEY or OMNI_FLASH_API_URL (video)")
    if not status["tts"]:
        missing.append("ELEVENLABS_API_KEY or TTS_API_URL (voice-over)")
    if missing:
        raise ValueError("Missing settings in .env: " + "; ".join(missing) + ".")
    # the thread gets plain values: it must not touch st.session_state
    context = {"package": ss.package, "product": ss.product or {}, "media": dict(ss.media),
               "campaign": ensure_campaign(), "trends": ss.trends}
    username = ss.username
    images, videos, voices = ImageProvider(), VideoProvider(), voice_provider()

    def work(progress):
        try:
            return generate_media(context["package"], context["product"], product_image, voice, context["campaign"],
                                  images, videos, voices, max_video_repairs=SETTINGS.max_video_repairs,
                                  stage=stage, progress=progress)
        finally:  # scripts may have been adjusted: keep them even if the page is gone or a later step failed
            try:
                save_draft(username, snapshot_project(context["product"], context["package"], context["trends"],
                                                      context["media"]))
            except Exception as e:
                log_event(SETTINGS.audit_log_path, "autosave_error", user=username, error=str(e))

    return jobs.start(username, work, stage, context)


def _draw_progress(box, job: jobs.Job) -> None:
    states = dict(job.status)
    package = job.context["package"]
    total = len(package["tts_scripts"]) + len(package["hooks"]) + len(package["body_pool"])
    finished = sum(state == "Completed" or state.startswith("esuat") for state in states.values())
    with box.container():
        st.progress(min(1.0, finished / max(1, total)), text=f"{finished} of {total} completed")
        if states:
            rows = [(nice(item), nice_state(state)) for item, state in sorted(states.items())]
            st.dataframe(pd.DataFrame(rows, columns=["Element", "Status"]), hide_index=True, width="stretch")


def _apply(job: jobs.Job) -> bool:
    """Move a finished job's result into the session. True when the page had lost the package."""
    ss = st.session_state
    restored = ss.package is None
    if restored:
        for key in ("package", "product", "media", "campaign", "trends"):
            ss[key] = job.context[key]
    ss.job_error = str(job.error) if job.error else ""
    generated = job.result
    same_inputs = all(ss.media.get(key) == job.context["media"].get(key)
                      for key in ("product_image", "voice_reference"))
    if generated is not None and same_inputs and generated["campaign_id"] == campaign_id_for(ss.package):
        ss.media["preview"] = generated  # the frames stay visible for review
        if job.stage == "all":
            ss.media["generated"] = generated
        else:
            ss.media.pop("generated", None)
        clear_assembled()  # masters of an older generation no longer match
    elif generated is not None:
        ss.job_error = "The package or files changed during generation; completed items remain cached."
    return restored


def _finish(job: jobs.Job) -> bool:
    restored = _apply(job)
    jobs.discard(st.session_state.username)
    if job.error:
        audit("generate_media_error", error=str(job.error))
    else:
        audit("generate_media", stage=job.stage, reused=len(job.result.get("reused", [])))
    return restored


def apply_finished_job() -> None:
    """Take the result of a generation that ended while the page was elsewhere, or gone."""
    job = jobs.get(st.session_state.username)
    if job and job.done.is_set():
        _finish(job)


def _follow(job: jobs.Job) -> None:
    """Show live progress until the job ends, then take its result."""
    box = st.empty()
    while not job.done.wait(0.5):
        _draw_progress(box, job)
    _draw_progress(box, job)
    if _finish(job):
        st.rerun()  # the sidebar was drawn without the product


def _run(stage: str) -> None:
    try:
        job = auto_generate_media(stage)
    except Exception as e:
        st.error(str(e))
        audit("generate_media_error", error=str(e))
        return
    _follow(job)
    st.rerun()  # the sidebar shows the finished step


def _show_outcome() -> None:
    """What the last run could not do; stays on screen until the next one."""
    if st.session_state.job_error:
        st.error(nice(st.session_state.job_error))
    preview = st.session_state.media.get("preview")
    if not preview:
        return
    for item_id, message in sorted(preview.get("failed", {}).items()):
        st.error(f"{nice(item_id)} failed: {nice(message)}")
    if preview.get("failed"):
        st.info("The remaining items were kept. Run Step 1 again (only failed items will be retried). If the provider rejects "
                "the content, edit that item's copy in the Product step.")
    for script_id, change in preview.get("script_changes", {}).items():
        st.info(f"{nice(script_id)}: the script was adjusted to fit the voice-over duration: {change['new']}")


def _reject(item_id: str) -> None:
    preview = st.session_state.media["preview"]
    reject_image(preview, item_id)
    preview.setdefault("rejected", []).append(item_id)


def _accept_clip(item_id: str) -> None:
    accept_video(st.session_state.media["preview"], item_id)
    clear_assembled()


def _redo_clip(item_id: str) -> None:
    reject_video(st.session_state.media["preview"], item_id)
    st.session_state.media.pop("generated", None)  # incomplete until Step 2 runs again
    clear_assembled()


def _grid(items: list, columns: int):
    """Yield (column, item) pairs, row by row."""
    for start in range(0, len(items), columns):
        for column, item in zip(st.columns(columns), items[start:start + columns]):
            yield column, item


def _ordered(ids) -> list[str]:
    return sorted(ids, key=lambda item_id: (not item_id.startswith("HOOK"), item_id))


def _review_frames(preview: dict) -> None:
    rejected = preview.get("rejected", [])
    st.subheader("Start frames")
    for column, item_id in _grid(_ordered(preview["images"]), 4):
        with column, st.container(border=True):
            st.image(preview["images"][item_id]["data"], caption=nice(item_id))
            if item_id in rejected:
                chip("Needs regeneration", "warn")
            st.button("Regenerate image", key=f"redo_{item_id}", on_click=_reject, args=(item_id,),
                      disabled=item_id in rejected, width="stretch")
    if rejected:
        st.info("Run Step 1 again to regenerate only the marked images.")


def _review_clips(videos: dict) -> None:
    st.subheader("Videos")
    unverified = sum(bool(item.get("unverified")) for item in videos.values())
    if unverified:
        st.error(f"Automatic product verification failed for {unverified} videos.")
    for column, item_id in _grid(_ordered(videos), 3):
        item = videos[item_id]
        with column, st.container(border=True):
            st.video(item["data"])
            st.markdown(f"**{nice(item_id)}**")
            if item.get("rejected"):
                chip("Will be regenerated in Step 2", "warn")
            elif item.get("needs_review"):
                chip("Needs review", "warn")
                st.caption("; ".join(map(str, item["needs_review"])))
                st.button("Accept clip", key=f"ok_{item_id}", on_click=_accept_clip, args=(item_id,),
                          width="stretch")
            else:
                chip("Verified", "ok")
            if item.get("unverified"):
                st.warning(f"The product was not verified automatically. Please review it yourself. {item['unverified']}")
            st.button("Regenerate clip", key=f"redo_video_{item_id}", on_click=_redo_clip, args=(item_id,),
                      disabled=bool(item.get("rejected")), width="stretch")


def _budget_scope() -> str:
    product = st.session_state.product or {}
    photo = st.session_state.media.get("product_image")
    return sha256_bytes(photo["data"]) + "|" + product.get("url", "") if photo else ""


def _show_spend() -> None:
    scope = _budget_scope()
    spent = spent_for(scope) if scope else 0
    if spent:
        limit = f" of {SETTINGS.budget_limit:g}" if SETTINGS.budget_limit else ""
        st.caption(f"Estimated spend for this product: {spent:g}{limit}.")
        st.button("Reset spend counter", on_click=reset_spent, args=(scope,), type="tertiary")


def _waiting_in_batch() -> bool:
    """Warn before paying a second time for frames that a Batch job is already making."""
    media = st.session_state.media
    if not (st.session_state.package and media.get("product_image") and SETTINGS.gemini_api_key):
        return False
    waiting = waiting_in_batch(st.session_state.username, st.session_state.package, st.session_state.product or {},
                               media["product_image"], SETTINGS.image_model)
    if not waiting:
        return False
    st.warning(f"{len(waiting)} images are waiting in a Batch job. Refresh their status in Batch Jobs.")
    return not st.checkbox("Generate them now anyway (you will be charged twice)")


def _show_estimate() -> None:
    media = st.session_state.media
    ready = st.session_state.package and media.get("product_image") and media.get("voice_reference")
    if not ready or not all(media_providers_configured().values()):
        return
    try:
        counts = estimate_generation(st.session_state.package, st.session_state.product or {}, media["product_image"],
                                     media["voice_reference"], ImageProvider(), VideoProvider(), voice_provider())
    except Exception as e:  # the estimate is informative only
        st.caption(f"Estimate unavailable: {e}")
        return
    budget = Budget.from_settings()
    cost = budget.estimate(images=counts["image"], videos=counts["video"], tts=counts["tts"])
    columns = st.columns(4)
    columns[0].metric("Images to generate", counts["image"])
    columns[1].metric("Videos to generate", counts["video"],
                      help=f"With retries, this could reach {counts['video'] * (SETTINGS.max_video_repairs + 1)}.")
    columns[2].metric("Voice-overs to generate", counts["tts"])
    columns[3].metric("Cost estimat", f"{cost:g}" if cost else "necunoscut",
                      help="Set COST_IMAGE, COST_VIDEO, and COST_TTS in .env.")
    if budget.limit and not all((SETTINGS.cost_image, SETTINGS.cost_video, SETTINGS.cost_tts)):
        st.warning("BUDGET_LIMIT is set, but some prices are missing; the limit cannot be enforced correctly.")


def render_generation_tab() -> None:
    header("Images & Videos", "Generate voice-overs and images first. After reviewing them, generate the videos.")
    running = jobs.get(st.session_state.username)
    if running:  # started before a click or a refresh: keep following it
        _follow(running)
        st.rerun()  # drop clicks made meanwhile, so that they cannot start a second run
    if not st.session_state.package:
        st.info("No ad plan yet.")
        st.button("Go to Product", type="primary", on_click=go, args=("product",))
        return
    status = media_providers_configured()
    missing = [label for key, label in (("image", "images"), ("video", "video"), ("tts", "voice-over")) if not status[key]]
    if missing:
        st.warning(f"Not configured in .env: {', '.join(missing)}. See the README for the required API keys.")
    if not (SETTINGS.openai_api_key or SETTINGS.gemini_api_key):
        st.warning("Product identity in generated images cannot be verified automatically (an OpenAI or Gemini API key is missing).")
    model_problem = retired_model_warning(SETTINGS.vision_model) if SETTINGS.openai_api_key else ""
    if model_problem:
        st.error(model_problem.replace("OPENAI_MODEL", "OPENAI_VISION_MODEL or OPENAI_MODEL"))
    _show_estimate()
    _show_spend()
    blocked = _waiting_in_batch()

    campaign = ensure_campaign()
    preview = st.session_state.media.get("preview")
    rejected = (preview or {}).get("rejected", [])
    ready = bool(preview and preview["campaign_id"] == campaign.id and not rejected
                 and (not preview.get("failed") or preview.get("videos")))
    done = bool(st.session_state.media.get("generated", {}).get("qa", {}).get("pass"))
    first, second = st.columns(2)
    if first.button("Step 1: Generate voice-overs and images", key="step1", type="secondary" if ready else "primary",
                    disabled=blocked, width="stretch"):
        _run("preview")
    if second.button("Step 2: Generate videos", key="step2", type="primary" if ready and not done else "secondary",
                     disabled=not ready, width="stretch"):
        _run("all")
    _show_outcome()
    if preview and preview.get("videos"):
        _review_clips(preview["videos"])
    if preview and preview.get("images"):
        if preview.get("videos"):
            with st.expander("Start frames"):
                _review_frames(preview)
        else:
            _review_frames(preview)
    if done:
        next_step("ads", "Continue to Ads")
