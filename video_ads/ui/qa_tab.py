"""Step 3: assemble every ad, watch it and approve the final version."""
from __future__ import annotations

import html
import tempfile
from pathlib import Path

import streamlit as st

from video_ads.config import SETTINGS
from video_ads.content.claims import package_claims_qa
from video_ads.content.rules import expected_bodies
from video_ads.files import safe_filename
from video_ads.generation.assembly import assemble_generated_ads
from video_ads.media.assembly import assemble_ad
from video_ads.media.images import validate_image
from video_ads.quality.package import package_qa
from video_ads.storage.approvals import ApprovalStore
from video_ads.ui.session import approval_fingerprint, audit, clear_assembled, ensure_campaign
from video_ads.ui.theme import angle_name, chip, go, header, next_step, nice, storyboard, timeline


def set_approval(campaign_id: str, ad_id: str, status: str) -> None:
    fingerprint = approval_fingerprint(st.session_state, campaign_id, ad_id)
    ApprovalStore(scope=campaign_id).set(ad_id, status, st.session_state.username, note=fingerprint or "")
    st.session_state.export_zip = None  # an export built before this decision is out of date
    audit(f"{status}_ad", ad=ad_id, campaign=campaign_id)


STATUS = {"approved": ("Approved", "ok"), "rejected": ("Rejected", "bad"), "review": ("Needs review", "warn"),
          "stale": ("Reapproval required", "warn"), "draft": ("Not approved", "idle")}


def _assemble(generated: dict, bgm, burn: bool) -> None:
    if not (generated.get("videos") and generated.get("audio")):
        st.error("Generate the clips first (Step 2).")
        return
    try:
        campaign = ensure_campaign()
        if generated.get("campaign_id") != campaign.id:
            raise ValueError("These clips belong to a different plan version. Generate them again.")
        bgm_obj = {"name": safe_filename(bgm.name), "data": bgm.getvalue()} if bgm else None
        with st.spinner("Assembling ads..."):
            masters = assemble_generated_ads(generated, campaign, bgm=bgm_obj, burn_subtitles=burn)
    except Exception as e:
        st.error(nice(e))
        audit("assemble_error", error=str(e))
        return
    st.session_state.final_videos = masters
    st.session_state.final_campaign_id = campaign.id
    first = next(iter(masters.values())) if masters else None
    st.session_state.final_video = first["data"] if first else None
    st.session_state.export_zip = None
    audit("assemble_ads", count=len(masters))
    st.success(f"{len(masters)} ads assembled.")


def _apply_remix() -> None:
    st.session_state.remix = st.session_state.w_remix
    clear_assembled()


def _render_ads() -> None:
    campaign = ensure_campaign()
    approval = ApprovalStore(scope=campaign.id)
    frames = (st.session_state.media.get("preview") or {}).get("images", {})
    scripts = {s["id"]: s["script"] for s in st.session_state.package["tts_scripts"]}
    waiting = False
    for number, ad in enumerate(campaign.ads, 1):
        fingerprint = approval_fingerprint(st.session_state, campaign.id, ad.id)
        current = approval.get(ad.id)["status"]
        if current == "approved" and not approval.is_approved(ad.id, fingerprint):
            current = "stale"
        waiting = waiting or fingerprint is None
        master = st.session_state.final_videos.get(ad.id)
        with st.container(border=True):
            picture, words = st.columns([2, 3], gap="large")
            with picture:
                if master:
                    st.video(master["data"])
                else:
                    clips = [ad.hook_id, *ad.body_ids]
                    storyboard(clips, frames)
                    timeline(len(clips), len(clips) * SETTINGS.duration / SETTINGS.speed)
            with words:
                st.markdown(f"**Ad {number}**: {angle_name(ad.angle)}")
                chip(*STATUS.get(current, STATUS["draft"]))
                st.html(f'<div class="script">{html.escape(scripts.get(ad.tts_id, ""))}</div>')
                approve, reject = st.columns(2)
                approve.button("Approve", key="ap" + ad.id, on_click=set_approval, width="stretch",
                               args=(campaign.id, ad.id, "approved"), disabled=fingerprint is None,
                               type="secondary" if current == "approved" else "primary")
                reject.button("Respinge", key="rj" + ad.id, on_click=set_approval, width="stretch",
                              args=(campaign.id, ad.id, "rejected"))
                if master:
                    with st.expander("Technical checks"):
                        st.json(master["qa"])
    if waiting:
        st.caption("Approval applies to the final version: assemble the ads first.")
    if st.button("Mark for review", type="tertiary"):
        for ad in campaign.ads:
            approval.set(ad.id, "review", st.session_state.username)
        st.rerun()


def _render_checks(package: dict) -> None:
    media = st.session_state.media
    n = len(package["hooks"])
    qa = package_qa(package, n, expected_bodies(package, n))
    claims = package_claims_qa(package, st.session_state.product or {})
    checks = [("Creative plan", qa["status"] == "PASS"), ("Claims in copy", claims["pass"])]
    photo = validate_image(media["product_image"]["data"]) if media.get("product_image") else None
    if photo:
        checks.append(("Product photo", photo["message"] == "PASS"))
    generated = media.get("generated", {}).get("qa")
    if generated:
        checks.append(("Generated videos", bool(generated.get("pass"))))
    with st.expander(f"Checks: {sum(ok for _, ok in checks)} of {len(checks)} passed"):
        for label, ok in checks:
            st.markdown(f":material/{'check_circle' if ok else 'error'}: {label}")
        st.json({"photo": photo, "package": qa, "claims": claims, "generated_media": generated}, expanded=False)


def _render_manual(bgm) -> None:
    media = st.session_state.media
    with st.expander("I have my own clips: assemble manually"):
        hook = st.file_uploader("Hook clip", type=["mp4", "mov", "webm"])
        bodies = st.file_uploader("Body clips", type=["mp4", "mov", "webm"], accept_multiple_files=True)
        voice = st.file_uploader("Voice-over file", type=["mp3", "wav", "m4a", "ogg"])
        if hook:
            media["hook_video"] = {"name": safe_filename(hook.name), "data": hook.getvalue()}
        if bodies:
            media["body_videos"] = [{"name": safe_filename(x.name), "data": x.getvalue()} for x in bodies]
        if voice:
            media["tts_audio"] = {"name": safe_filename(voice.name), "data": voice.getvalue()}
        if st.button("Assemble final video manually"):
            _assemble_manual(bgm)


def _assemble_manual(bgm) -> None:
    media = st.session_state.media
    hook = media.get("hook_video")
    bodies = media.get("body_videos", [])
    audio = media.get("tts_audio")
    if not hook or not audio:
        st.error("A hook clip and a voice-over file are required.")
    else:
        with tempfile.TemporaryDirectory() as td, st.spinner("Assembling final video manually..."):
            root = Path(td)
            hp = root / f"hook_{hook['name']}"  # prefixes keep two uploads with the same name apart
            hp.write_bytes(hook["data"])
            ap = root / f"tts_{audio['name']}"
            ap.write_bytes(audio["data"])
            body_paths = []
            for i, x in enumerate(bodies):
                bp = root / f"body{i:02d}_{x['name']}"
                bp.write_bytes(x["data"])
                body_paths.append(str(bp))
            bgm_path = None
            if bgm:
                bg = root / f"bgm_{safe_filename(bgm.name)}"
                bg.write_bytes(bgm.getvalue())
                bgm_path = str(bg)
            out = root / f"Manual_Master_{SETTINGS.width}x{SETTINGS.height}_4x5_{SETTINGS.speed:.2f}x.mp4"
            # The voice of a manual upload is a normal-speed TTS: speed it up by the configured factor.
            ok, msg = assemble_ad(str(hp), body_paths, str(ap), str(out), SETTINGS.speed,
                                     SETTINGS.assembly_audio_speed, bgm_path)
            if ok:
                data = out.read_bytes()
                st.session_state.final_video = data
                st.video(data)
                audit("manual_assemble")
                st.success("Manual final video ready. " + msg)
            else:
                st.error(msg)


def render_qa_tab() -> None:
    header("Ads", "Assemble, review, and approve the final version of each ad.")
    media = st.session_state.media
    package = st.session_state.package
    bgm = None
    if package:
        n = len(package["hooks"])
        remix_column, caption_column, music_column = st.columns([2, 1, 2])
        with remix_column:
            if n > 1:
                st.number_input("Remix variation", 0, n - 1, key="w_remix", on_change=_apply_remix,
                                help="Alternative frame pairings without generating anything again.",
                                value=min(st.session_state.remix, n - 1))
        with caption_column:
            burn = st.toggle("Burn captions into video", value=SETTINGS.burn_subtitles, on_change=clear_assembled)
        with music_column:
            bgm = st.file_uploader("Background music (optional)", type=["mp3", "wav"])
        if st.button("Assemble ads", key="assemble", type="secondary" if st.session_state.final_videos else "primary"):
            _assemble(media.get("generated", {}), bgm, burn)
        _render_ads()
        _render_checks(package)
    else:
        st.info("No ad plan yet.")
        st.button("Go to Product", type="primary", on_click=go, args=("product",))
    _render_manual(bgm)
    if package and ApprovalStore(scope=ensure_campaign().id).all_approved([a.id for a in ensure_campaign().ads]):
        next_step("export", "Continue to Export")
