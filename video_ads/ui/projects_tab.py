"""Saved versions of a campaign and the disk used by cached media."""
from __future__ import annotations

import json

import streamlit as st

from video_ads.config import SETTINGS
from video_ads.files import sha256_bytes
from video_ads.storage.database import load_projects, save_project
from video_ads.storage.asset_registry import AssetRegistry
from video_ads.storage.project_files import snapshot_project
from video_ads.ui.session import apply_snapshot, audit, ensure_campaign
from video_ads.ui.theme import header


def _media_summary(media: dict) -> list[dict]:
    rows = []
    for key, value in media.items():
        if isinstance(value, dict) and value.get("data"):
            rows.append({"key": key, "name": value.get("name"), "sha256": sha256_bytes(value["data"])})
        elif isinstance(value, list):  # e.g. uploaded body videos
            for i, item in enumerate(value):
                if isinstance(item, dict) and item.get("data"):
                    rows.append({"key": f"{key}[{i}]", "name": item.get("name"), "sha256": sha256_bytes(item["data"])})
        else:
            rows.append({"key": key, "name": None, "sha256": ""})
    return rows


def _disk_section() -> None:
    st.subheader("Disk usage")
    registry = AssetRegistry(SETTINGS.asset_registry_path)
    files, size = registry.usage()
    st.caption(f"Cached media available for reuse: {files} files, {size / 1e6:.1f} MB.")
    with st.expander("Delete old media"):
        days = st.number_input("Delete files older than (days)", 0, 365, 30)
        sure = st.checkbox("I understand that deleted media will need to be paid for again if regenerated")
        if st.button("Delete old media", disabled=not sure):
            removed, freed = registry.prune(days)
            audit("prune_media", files=removed)
            st.success(f"Deleted {removed} files ({freed / 1e6:.1f} MB).")


def _save(name: str) -> None:
    if not st.session_state.package:
        st.warning("There is no plan to save.")
        return
    campaign = ensure_campaign()
    payload = snapshot_project(st.session_state.product, st.session_state.package, st.session_state.trends,
                               st.session_state.media)
    payload.update(campaign=campaign.to_dict(), media=_media_summary(st.session_state.media))
    version = save_project(st.session_state.username, name or "Proiect Nou", payload)
    st.success(f"Versiune salvată (v{version}).")


def render_projects_tab() -> None:
    header("Projects", "Save the campaign so you can reopen it, including media you have already paid to generate.")
    name_column, button_column = st.columns([3, 1], vertical_alignment="bottom")
    with name_column:
        name = st.text_input("Project name", placeholder="e.g. Blender, winter campaign")
    with button_column:
        clicked = st.button("Save current version", type="primary", width="stretch")
    if clicked:
        _save(name)
    for project_id, title, data, created, version in load_projects(st.session_state.username):
        with st.container(border=True):
            info, action = st.columns([4, 1], vertical_alignment="center")
            payload = json.loads(data)
            product = (payload.get("product") or {}).get("title", "")
            info.markdown(f"**{title}**, version {version}")
            info.caption(f"{product}. {len((payload.get('package') or {}).get('hooks', []))} ads.")
            action.button("Open", key=f"load_{project_id}", on_click=apply_snapshot, args=(data,), width="stretch")
    _disk_section()
