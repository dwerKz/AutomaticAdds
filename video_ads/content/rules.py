"""Creative package rules: sizes, normalisation and validation."""
from __future__ import annotations

import re

from video_ads.config import SETTINGS


NEGATIVE_PROMPT = (
    "morphing, warped hands, extra or fused fingers, distorted face, unnatural blinking, flickering textures, "
    "melting or deforming product shape, blurry fast motion, jerky or stuttering movement, inconsistent lighting, "
    "text or watermark artifacts, low quality, duplicated limbs, plastic-looking skin, uncanny expression, "
    "abrupt camera jump"
)

ANGLES = ["problem-solution", "surprising discovery", "time saved", "money/value",
          "skepticism to satisfaction", "practical demonstration", "social proof", "personal recommendation"]

# Body slots in the order they are used. The FIRST FOUR already cover every required context
# (senior, child, middle-aged, family / indoor, outdoor, nature / 3 close-ups), so even the smallest pool
# (4 frames, N=2) satisfies validate_package. (type, subject, place, action)
BODY_SPECS = [
    ("close-up", "close-up of a senior woman's hands", "bright home kitchen",
     "operating the main feature of the product once"),
    ("close-up", "close-up of a child's hands with an adult guiding gently", "sunny garden",
     "pressing one control of the product once"),
    ("close-up", "close-up of a middle-aged man's hands", "quiet forest trail",
     "demonstrating one practical function of the product"),
    ("family", "family of four (mother, father and two children)", "city park",
     "using the product together in one simple motion"),
    ("adult", "woman in her late 20s", "modern bathroom", "using one feature of the product once"),
    ("middle-aged", "middle-aged woman in her mid 40s", "cozy living room",
     "using the product with one steady hand motion"),
    ("senior", "calm senior man in his late 60s", "small home office", "holding and showing the product once"),
    ("child", "child around 10 with an adult nearby", "sunny backyard",
     "trying one simple function under adult supervision"),
    ("nature", "hiker in his early 30s", "mountain lake shore",
     "using the product once during a calm outdoor moment"),
    ("interior", "man in his early 40s", "comfortable bedroom", "giving one indoor practical demonstration"),
]

TYPES = [s[0] for s in BODY_SPECS]  # kept for backward compatibility

TTS_MIN_WORDS, TTS_MAX_WORDS = 33, 37  # 8.8-9.9 s at 150 words per minute, after the 1.5x speed-up

# Used instead of the child and family slots when minors are not allowed (same order, same coverage).
ADULT_SLOTS = {
    1: ("close-up", "close-up of a young adult woman's hands", "sunny garden", "pressing one control of the product once"),
    3: ("group", "group of three adult friends", "city park", "using the product together in one simple motion"),
    7: ("adult", "man in his early 30s", "sunny backyard", "trying one simple function of the product"),
}
_MINOR_RE = re.compile(r"\b(child|children|kid|kids|baby|babies|toddler|infant|teen|teens|teenager|teenagers|boy|girl|"
                       r"son|daughter|family of)\b", re.I)


def body_specs():
    if SETTINGS.allow_minors:
        return BODY_SPECS
    return [ADULT_SLOTS.get(i, spec) for i, spec in enumerate(BODY_SPECS)]


def items_with_minors(package):
    """Ids of hooks and body frames whose prompts show a child or teenager."""
    items = package.get("hooks", []) + package.get("body_pool", [])
    return [x.get("id") for x in items
            if _MINOR_RE.search(f"{x.get('image_prompt', '')} {x.get('video_prompt', '')}")]


def body_count(n):
    """Two body frames per ad, so that no generated (and paid) frame stays unused."""
    return max(2, 2 * n)


def expected_bodies(package, n):
    """The pool size to validate against: packages saved earlier may hold up to 2.25 x N frames."""
    size = len(package.get("body_pool", package.get("bodies", [])))
    return size if body_count(n) <= size <= max(body_count(n), round(2.25 * n)) else body_count(n)


def _normalize(data):
    # Backward compatibility: V5 used `bodies` while the campaign schema uses `body_pool`.
    if "body_pool" not in data and "bodies" in data:
        data["body_pool"] = data["bodies"]
    if "bodies" not in data and "body_pool" in data:
        data["bodies"] = data["body_pool"]
    if "tts_scripts" not in data and "scripts" in data:
        data["tts_scripts"] = data["scripts"]
    if "scripts" not in data and "tts_scripts" in data:
        data["scripts"] = data["tts_scripts"]
    for i, h in enumerate(data.get("hooks", []), 1):
        if isinstance(h, dict):
            h.setdefault("id", f"HOOK_{i:02d}")
            h.setdefault("marketing_angle", ANGLES[(i - 1) % len(ANGLES)])
    for i, b in enumerate(data.get("body_pool", []), 1):
        if isinstance(b, dict):
            b.setdefault("id", f"BODY_{i:02d}")
    for i, s in enumerate(data.get("tts_scripts", []), 1):
        if isinstance(s, dict):
            s.setdefault("id", f"TTS_{i:02d}")
            s.setdefault("ad", i)
            s.setdefault("marketing_angle", ANGLES[(i - 1) % len(ANGLES)])
    data["bodies"] = data.get("body_pool", [])
    data["scripts"] = data.get("tts_scripts", [])
    return data


def _script_words(text):
    return len(re.findall(r"\S+", text or ""))


def validate_package(data, n):
    data = _normalize(data)
    bodies = data.get("body_pool", [])
    scripts = data.get("tts_scripts", [])
    hooks = data.get("hooks", [])
    if len(hooks) != n or len(scripts) != n or len(bodies) != expected_bodies(data, n):
        raise ValueError(f"Output count mismatch: hooks={len(hooks)}, body={len(bodies)}, tts={len(scripts)}, "
                         f"expected body={body_count(n)}.")
    if not all(isinstance(x, dict) for x in hooks + bodies + scripts):
        raise ValueError("Every hook, body and TTS entry must be a JSON object.")
    for label, items in (("hook", hooks), ("body", bodies), ("TTS", scripts)):
        ids = [str(x.get("id")) for x in items]
        if len(set(ids)) != len(ids):
            raise ValueError(f"Duplicate {label} ids.")
    negative = data.get("negative_prompt", "")
    if not negative or len(negative) >= 500:
        raise ValueError("Negative prompt must be under 500 characters.")
    if not all(x.get("image_prompt") and x.get("video_prompt") for x in hooks + bodies):
        raise ValueError("Missing image/video prompt (every hook and body needs image_prompt and video_prompt).")
    if len({(x.get("video_prompt", "").lower()) for x in hooks}) < min(2, n):
        raise ValueError("Hook video actions are not sufficiently varied.")
    body_prompts = [x.get("video_prompt", "").lower() for x in bodies]
    if len(set(body_prompts)) < len(body_prompts):
        raise ValueError("Body actions must be unique; duplicate prompts detected.")
    if not all(x.get("script") for x in scripts):
        raise ValueError("Missing TTS script.")
    if len({x.get("marketing_angle") for x in scripts}) < min(3, n):
        raise ValueError("TTS marketing angles are not sufficiently varied.")
    if len({x.get("marketing_angle") for x in hooks}) < min(2, n):
        raise ValueError("Hook marketing angles are not sufficiently varied.")
    closeups = sum("close-up" in str(x.get("type", "")).lower() or "close-up" in str(x.get("image_prompt", "")).lower()
                   for x in bodies)
    if closeups < min(3, len(bodies)):
        raise ValueError("Body pool needs at least 3 close-up frames when pool size allows it.")
    corpus = " ".join((x.get("image_prompt", "") + " " + x.get("video_prompt", "")).lower() for x in bodies)
    # The master prompt asks for demographic/context coverage across the pool; enforce it when the pool is
    # large enough to make it meaningful.
    if len(bodies) >= 4:
        for token in ("senior", "middle-aged") + (("child", "family") if SETTINGS.allow_minors else ()):
            if token not in corpus:
                raise ValueError(f"Body pool missing required context: {token}.")
        location_groups = {
            "indoor": ("indoor", "interior", "kitchen", "bathroom", "living room", "bedroom", "office"),
            "outdoor": ("outdoor", "backyard", "terrace", "park", "outside"),
            "nature": ("nature", "garden", "forest", "lake", "mountain", "trail", "park"),
        }
        for label, tokens in location_groups.items():
            if not any(t in corpus for t in tokens):
                raise ValueError(f"Body pool missing required location context: {label}.")
    return data
