"""QA of the whole creative package."""
from __future__ import annotations

def prompt_qa(text: str, required=()):
    t = (text or "").lower()
    checks = {x: (x.lower() in t) for x in required}
    score = 100.0 - sum(15 for ok in checks.values() if not ok) - (20 if len(text or "") < 40 else 0)
    return {"score": max(0, score), "checks": checks, "pass": score >= 70}


def package_qa(package, n, body_count_expected):
    from video_ads.quality.scripts import package_creative_qa
    from video_ads.quality.diversity import body_distribution_qa, diversity_qa

    issues, score = [], 100
    hooks = package.get("hooks", [])
    bodies = package.get("body_pool", package.get("bodies", []))
    scripts = package.get("tts_scripts", package.get("scripts", []))
    if len(hooks) != n:
        issues.append("hook count mismatch"); score -= 20
    if len(scripts) != n:
        issues.append("TTS count mismatch"); score -= 20
    if len(bodies) != body_count_expected:
        issues.append("body count mismatch"); score -= 20
    neg = package.get("negative_prompt", "")
    if not neg or len(neg) >= 500:
        issues.append("negative prompt invalid"); score -= 15
    if len({x.get("marketing_angle") for x in scripts}) < min(3, n):
        issues.append("low TTS angle variation"); score -= 10
    closeups = sum(
        "close-up" in str(x.get("type", "")).lower() or "close-up" in str(x.get("image_prompt", "")).lower()
        for x in bodies
    )
    if closeups < min(3, len(bodies)):
        issues.append("fewer than 3 close-ups"); score -= 10
    cq = package_creative_qa(package)
    issues.extend(cq["issues"]); score -= min(20, 5 * len(cq["issues"]))
    dq = diversity_qa(hooks)
    issues.extend(dq["issues"]); score -= 0 if dq["pass"] else 10
    # Covers senior / child / middle-aged / family and indoor / outdoor / nature in one place
    dist = body_distribution_qa(bodies)
    issues.extend(f"missing body coverage: {x}" for x in dist["missing"])
    score -= min(30, 5 * len(dist["missing"]))
    return {
        "score": max(0, score),
        "status": "PASS" if score >= 90 and not issues else "REVIEW" if score >= 70 else "FAIL",
        "issues": sorted(set(issues)),
        "creative": cq,
        "diversity": dq,
        "distribution": dist,
    }


def overall(scores):
    vals = [x for x in scores if isinstance(x, (int, float))]
    return round(sum(vals) / len(vals), 1) if vals else 0.0
