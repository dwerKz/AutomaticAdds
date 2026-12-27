"""Anti-duplicate and body-pool distribution checks."""
from __future__ import annotations

import re

from video_ads.config import SETTINGS


def prompt_signature(text):
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    stop = {"the", "a", "an", "and", "with", "product", "camera", "natural", "photorealistic", "vertical"}
    return {w for w in words if w not in stop}


def jaccard(a, b):
    a, b = prompt_signature(a), prompt_signature(b)
    return len(a & b) / max(1, len(a | b))


def diversity_qa(items, threshold=0.82):
    issues, pairs = [], []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            score = max(
                jaccard(items[i].get("image_prompt", ""), items[j].get("image_prompt", "")),
                jaccard(items[i].get("video_prompt", ""), items[j].get("video_prompt", "")),
            )
            if score >= threshold:
                pairs.append((items[i].get("id"), items[j].get("id"), round(score, 3)))
    if pairs:
        issues.append("creative items too similar")
    return {"pass": not issues, "issues": issues, "similar_pairs": pairs}

# Tokens are compared after hyphens are turned into spaces, so "family-of-four" == "family of four".
BODY_PERSON_GROUPS = {
    "senior": ("senior", "elderly", "older adult"),
    "child": ("child", "kid", "young boy", "young girl"),
    "middle-aged": ("middle aged", "mid 40s", "40s", "50s"),
    "family": ("family of 4", "family of four", "four person family"),
}

BODY_LOCATION_GROUPS = {
    "indoor": ("kitchen", "living room", "bathroom", "bedroom", "indoors", "interior", "home"),
    "outdoor": ("outdoor", "garden", "patio", "street", "park"),
    "nature": ("forest", "mountain", "beach", "lake", "nature", "trail"),
}


def _norm(text) -> str:
    return re.sub(r"\s+", " ", str(text or "").lower().replace("-", " "))


def body_distribution_qa(bodies):
    if len(bodies) < 4:  # same rule as content.rules.validate_package: coverage is meaningless for tiny pools
        return {"pass": True, "missing": [], "note": "pool too small for coverage check"}
    corpus = _norm(" ".join(f"{x.get('image_prompt', '')} {x.get('video_prompt', '')}" for x in bodies))
    required = {k: v for k, v in BODY_PERSON_GROUPS.items()
                if SETTINGS.allow_minors or k not in ("child", "family")}
    missing = [k for k, v in required.items() if not any(_norm(t) in corpus for t in v)]
    missing += [k for k, v in BODY_LOCATION_GROUPS.items() if not any(_norm(t) in corpus for t in v)]
    return {"pass": not missing, "missing": missing}
