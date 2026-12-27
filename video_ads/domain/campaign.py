"""Building a campaign (ads, hook/body matching) from a creative package."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from video_ads.config import SETTINGS
from video_ads.domain.models import Ad, Campaign
from video_ads.quality.diversity import body_distribution_qa, diversity_qa


def campaign_id_for(package: dict) -> str:
    """Stable id derived from the creative content: the same package always yields the same id."""
    core = {k: package.get(k) for k in ("hooks", "body_pool", "bodies", "tts_scripts", "scripts")}
    blob = json.dumps(core, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]


def make_campaign(package: dict, product: dict | None = None, remix: int = 0) -> Campaign:
    """`remix` pairs the same body frames differently, at no generation cost."""
    hooks = package.get("hooks", [])
    body = package.get("body_pool", package.get("bodies", []))
    scripts = package.get("tts_scripts", package.get("scripts", []))
    if len(hooks) != len(scripts):
        raise ValueError("Campaign requires one TTS script per hook.")
    if not body:
        raise ValueError("Campaign requires a non-empty body pool.")
    # bodies per ad: 2-3, never more than the pool has (otherwise the same body would repeat inside one ad)
    k = min(len(body), min(3, max(2, round(len(body) / max(1, len(hooks))))))
    ads = []
    for i in range(len(hooks)):
        idxs = []
        for j in range(k):
            index = (i * k + j + j * k * remix) % len(body)
            while index in idxs:
                index = (index + 1) % len(body)
            idxs.append(index)
        ids = [str(body[ix].get("id", f"BODY_{ix + 1:02d}")) for ix in idxs]
        ads.append(Ad(
            id=f"AD_{i + 1:02d}",
            hook_id=str(hooks[i].get("id", f"HOOK_{i + 1:02d}")),
            body_ids=ids,
            tts_id=str(scripts[i].get("id", f"TTS_{i + 1:02d}")),
            angle=str(scripts[i].get("marketing_angle", "general")),
        ))
    c = Campaign(id=campaign_id_for(package), product=product or {}, hooks=hooks, body_pool=body,
                 scripts=scripts, ads=ads)
    creative = diversity_qa(hooks)
    dist = body_distribution_qa(body)
    c.qa = {"preflight": {"creative_diversity": creative, "body_distribution": dist,
                          "pass": creative["pass"] and dist["pass"]}}
    return c


def build_manifest(campaign: Campaign, package: dict, assets=None):
    return {
        "schema_version": "8.0", "campaign_id": campaign.id,
        "technical": {"resolution": f"{SETTINGS.width}x{SETTINGS.height}", "aspect_ratio": SETTINGS.aspect,
                      "clip_seconds": SETTINGS.duration, "final_speed": SETTINGS.speed},
        "counts": {"ads": len(campaign.ads), "hooks": len(campaign.hooks), "body_pool": len(campaign.body_pool),
                   "tts": len(campaign.scripts)},
        "ads": [{"id": a.id, "hook_id": a.hook_id, "body_ids": a.body_ids, "tts_id": a.tts_id, "angle": a.angle,
                 "status": a.status} for a in campaign.ads],
        "assets": assets or {},
    }


def save_campaign(campaign, path):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(campaign.to_dict(), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return str(p)
