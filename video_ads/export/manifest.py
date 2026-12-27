"""Campaign manifest written into every export."""
from __future__ import annotations

import json
from pathlib import Path

from video_ads.config import SETTINGS


def write_manifest(root, campaign, package, registry=None, extra=None):
    """Write `<root>/manifest.json` and return it. `extra` is merged at top level (e.g. approval/QA verdicts)."""
    assets = registry.data if registry else {}
    manifest = {
        "schema_version": "8.0",
        "campaign_id": campaign.id,
        "technical": {"resolution": f"{SETTINGS.width}x{SETTINGS.height}", "aspect_ratio": SETTINGS.aspect,
                      "clip_duration_seconds": SETTINGS.duration, "final_speed": SETTINGS.speed},
        "product": campaign.product,
        "ads": [{"id": a.id, "hook_id": a.hook_id, "body_ids": a.body_ids, "tts_id": a.tts_id, "angle": a.angle,
                 "status": a.status} for a in campaign.ads],
        "asset_registry": assets,
        "qa": campaign.qa,
        "generation_policy": {
            "no_fake_media": True, "unsupported_claims": "reject", "human_approval_required": True,
            "strict_visual_qa": SETTINGS.strict_visual,
            "claims_guard": "reject", "resume_supported": True, "integrity_sha256": True,
        },
    }
    if extra:
        manifest.update(extra)
    p = Path(root) / "manifest.json"
    p.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return manifest
