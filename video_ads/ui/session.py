"""Session state helpers shared by the tabs."""
from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from video_ads.config import SETTINGS
from video_ads.domain.campaign import campaign_id_for, make_campaign
from video_ads.files import sha256_bytes
from video_ads.storage.audit_log import log_event
from video_ads.storage.database import save_draft
from video_ads.storage.project_files import restore_project, snapshot_project


def init_state() -> None:
    """Create the missing session keys. The dict is built per call, so sessions never share mutable values."""
    defaults = {
        "logged_in": False, "username": "", "package": None, "product": None, "trends": [], "media": {},
        "final_video": None, "final_videos": {}, "final_campaign_id": None, "campaign": None,
        "page": "product", "form": {}, "applied_uploads": {}, "job_error": "", "regen_counter": 0, "remix": 0, "campaign_remix": 0, "flash": None, "export_zip": None, "export_name": None, "export_info": None,
    }
    for key, value in defaults.items():
        st.session_state.setdefault(key, value)


def audit(event: str, **data) -> None:
    try:
        log_event(SETTINGS.audit_log_path, event, user=st.session_state.get("username") or None, **data)
    except OSError:  # an unwritable log must never take the UI down
        pass


def show_df(df: pd.DataFrame) -> None:
    """Full-width table on every Streamlit version (`use_container_width` is deprecated in recent ones)."""
    try:
        st.dataframe(df, width="stretch", hide_index=True)
    except Exception:
        st.dataframe(df, use_container_width=True)


def flash(kind: str, message: str) -> None:
    st.session_state.flash = (kind, message)


def show_flash() -> None:
    item = st.session_state.flash
    if item:
        getattr(st, item[0])(item[1])
        st.session_state.flash = None


def autosave() -> None:
    """Keep the current package and inputs, so that a refresh or restart does not lose (paid) work."""
    ss = st.session_state
    if not ss.package:
        return
    try:
        payload = snapshot_project(ss.product, ss.package, ss.trends, ss.media)
        save_draft(ss.username, payload)
    except Exception as e:  # saving the draft must never take the page down
        audit("autosave_error", error=str(e))


def apply_snapshot(data: str) -> None:
    """Button callback: reopen a saved version or the automatically saved session."""
    try:
        restored = restore_project(json.loads(data))
    except ValueError as e:
        flash("error", str(e))
        return
    st.session_state.product = restored["product"]
    st.session_state.package = restored["package"]
    st.session_state.trends = restored["trends"]
    reset_generated_outputs()
    st.session_state.media = restored["media"]
    st.session_state.campaign = None
    st.session_state.remix = 0
    st.session_state.form = {}
    st.session_state.page = "product"
    if restored["missing"]:
        flash("warning", "Project loaded, but some files are missing (" + ", ".join(restored["missing"]) +
                         "): attach them in the Product step.")
    else:
        flash("success", "Project loaded. Previously generated media will be reused at no extra cost.")
    autosave()
    audit("load_project")


def ensure_campaign():
    package = st.session_state.package
    if not package:
        raise ValueError("Generate the package first.")
    cached = st.session_state.campaign
    # The campaign id is a hash of the package content: rebuild only when the package really changed.
    remix = st.session_state.remix
    if cached is None or cached.id != campaign_id_for(package) or st.session_state.campaign_remix != remix:
        st.session_state.campaign = make_campaign(package, st.session_state.product, remix)
        st.session_state.campaign_remix = remix
    return st.session_state.campaign


def approval_fingerprint(ss, campaign_id: str, ad_id: str) -> str | None:
    """What an approval of this ad would refer to now; None while the final version does not exist yet."""
    if ss.final_videos:
        item = ss.final_videos.get(ad_id)
        return item.get("fingerprint") if item and ss.final_campaign_id == campaign_id else None
    if ss.final_video:
        return "manual:" + sha256_bytes(ss.final_video)
    if ss.media.get("generated", {}).get("videos"):
        return None
    remix = getattr(ss, "remix", 0)  # prompts-only campaign: the texts and their pairing are reviewed
    return f"text:{remix}" if remix else "text"


def clear_assembled() -> None:
    st.session_state.final_videos = {}
    st.session_state.final_video = None
    st.session_state.final_campaign_id = None
    st.session_state.export_zip = None


def reset_generated_outputs() -> None:
    """Drop everything derived from the previous package: media, masters and any built zip."""
    st.session_state.media.pop("generated", None)
    st.session_state.media.pop("preview", None)
    st.session_state.job_error = ""
    st.session_state.final_videos = {}
    st.session_state.final_video = None
    st.session_state.final_campaign_id = None
    st.session_state.export_zip = None
    st.session_state.export_name = None
    st.session_state.export_info = None
