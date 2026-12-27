"""Step 4: the ZIP with the approved ads and the campaign material."""
from __future__ import annotations

import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import streamlit as st

from video_ads.content.claims import package_claims_qa
from video_ads.content.rules import expected_bodies
from video_ads.export.archive import build_campaign_zip, verify_zip, write_integrity
from video_ads.export.manifest import write_manifest
from video_ads.files import safe_filename
from video_ads.quality.package import package_qa
from video_ads.storage.approvals import ApprovalStore
from video_ads.storage.asset_registry import AssetRegistry
from video_ads.ui.session import approval_fingerprint, audit, ensure_campaign
from video_ads.ui.theme import chip, go, header, nice


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


def build_export() -> tuple[bytes, str, dict]:
    """Validate the gates, write the export tree, build the zip and verify it. Returns (bytes, name, verify)."""
    ss = st.session_state
    campaign = ensure_campaign()
    package = ss.package
    approval = ApprovalStore(scope=campaign.id)
    if not all(approval.is_approved(a.id, approval_fingerprint(ss, campaign.id, a.id)) for a in campaign.ads):
        raise ValueError("Toate reclamele trebuie să fie aprobate în forma lor finală înainte de export.")
    claims = package_claims_qa(package, ss.product or {})
    if not claims["pass"]:
        raise ValueError("Export blocked by claims QA: " + "; ".join(claims["issues"]))
    generated = ss.media.get("generated") or {}
    genqa = generated.get("qa", {})
    if generated and not genqa.get("pass"):
        raise ValueError("Export blocked: generated-media QA did not pass.")
    if generated and generated.get("campaign_id") != campaign.id:
        raise ValueError("The generated media belongs to a different package version. Run generation again.")
    if ss.final_videos and ss.final_campaign_id != campaign.id:
        raise ValueError("The assembled ads belong to a different package version. Assemble them again.")

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "campaign"
        for sub in ("prompts", "media", "ads", "qa"):
            (root / sub).mkdir(parents=True)
        _write_json(root / "prompts" / "package.json", package)
        _write_json(root / "prompts" / "campaign.json", campaign.to_dict())
        for key, value in ss.media.items():  # uploaded inputs; names are sanitised and prefixed (no overwrites)
            if key == "voice_reference":
                continue  # a sample of a real voice: never part of a ZIP that gets passed on
            if isinstance(value, dict) and value.get("data") and value.get("name"):
                (root / "media" / f"input_{key}_{safe_filename(value['name'])}").write_bytes(value["data"])
        media_paths = {}
        for group in ("images", "videos", "audio"):
            for item in generated.get(group, {}).values():
                (root / "media" / item["name"]).write_bytes(item["data"])
                media_paths[item["name"]] = f"media/{item['name']}"
        if ss.final_videos:
            for item in ss.final_videos.values():
                (root / "ads" / item["name"]).write_bytes(item["data"])
                if "srt_data" in item:
                    (root / "ads" / item["srt_name"]).write_bytes(item["srt_data"])
        elif ss.final_video:
            (root / "ads" / "manual_final_master.mp4").write_bytes(ss.final_video)
        n = len(campaign.ads)
        _write_json(root / "qa" / "package_qa.json", package_qa(package, n, expected_bodies(package, n)))
        _write_json(root / "qa" / "claims_qa.json", claims)
        if generated:
            _write_json(root / "qa" / "generated_media_qa.json",
                        {k: v for k, v in generated.items() if k not in ("images", "videos", "audio")})
        if ss.final_videos:
            _write_json(root / "qa" / "final_masters_qa.json", {k: v["qa"] for k, v in ss.final_videos.items()})

        # The manifest describes the assets of this export, with paths relative to the zip.
        def export_path(asset_id: str, rec: dict) -> str:
            kind = rec.get("kind")
            if kind == "video":
                name = f"{(rec.get('meta') or {}).get('item', asset_id)}.mp4"
            elif kind == "audio":
                name = generated.get("audio", {}).get(asset_id, {}).get("name", "")
            else:
                name = f"{asset_id}.jpg"
            return media_paths.get(name, "")

        registry = AssetRegistry(root / "asset_registry")
        for asset_id, rec in generated.get("registry", {}).items():
            registry.data[asset_id] = {**rec, "path": export_path(asset_id, rec)}
        registry.flush()
        write_manifest(root, campaign, package, registry, extra={
            "approved": True, "qa_pass": bool(claims["pass"] and (not generated or genqa.get("pass"))),
            "exported_by": ss.username, "exported_at": datetime.now(timezone.utc).isoformat()})
        write_integrity(root)
        out = Path(td) / "Campaign_V9_Production.zip"
        build_campaign_zip(root, None, out)
        Verifiedion = verify_zip(out)
        if not Verifiedion["pass"]:
            raise RuntimeError("Verificarea integritatii zip a esuat: " + str(Verifiedion.get("error")))
        return out.read_bytes(), out.name, Verifiedion


def _summary() -> None:
    ss = st.session_state
    campaign = ensure_campaign()
    store = ApprovalStore(scope=campaign.id)
    approved = sum(store.is_approved(a.id, approval_fingerprint(ss, campaign.id, a.id)) for a in campaign.ads)
    claims = package_claims_qa(ss.package, ss.product or {})["pass"]
    generated = ss.media.get("generated") or {}
    rows = [("Approved ads", f"{approved} of {len(campaign.ads)}", approved == len(campaign.ads)),
            ("Claims in copy", "Verified" if claims else "Issues found", claims),
            ("Media", "Verified" if generated.get("qa", {}).get("pass") else
             ("Issues found" if generated else "Text only"), bool(generated.get("qa", {}).get("pass")) or not generated)]
    with st.container(border=True):
        for label, value, ok in rows:
            name, state = st.columns([3, 1])
            name.markdown(label)
            with state:
                chip(value, "ok" if ok else "warn")


def render_export_tab() -> None:
    header("Export", "One archive containing approved ads, assets, and integrity checks.")
    if not st.session_state.package:
        st.info("No ad plan yet.")
        st.button("Go to Product", type="primary", on_click=go, args=("product",))
        return
    _summary()
    if st.button("Build archive", type="primary"):
        try:
            with st.spinner("Building archive..."):
                data, name, info = build_export()
        except Exception as e:
            st.session_state.export_zip = None
            st.error(nice(e))
            audit("export_error", error=str(e))
        else:
            st.session_state.export_zip, st.session_state.export_name = data, name
            st.session_state.export_info = info
            audit("export_campaign", files=info.get("files"))
            st.rerun()  # the sidebar shows the finished step
    # Outside the button branch: a download_button inside `if st.button(...)` disappears on the rerun
    # that the download click itself triggers.
    if st.session_state.export_zip:
        info = st.session_state.export_info or {}
        st.success(f"Archive ready: {info.get('files', '?')} files, {info.get('verified', '?')} verified (SHA-256).")
        st.download_button("Download archive", st.session_state.export_zip, st.session_state.export_name,
                           "application/zip", icon=":material/download:")
