"""Deterministic creative package, used when OpenAI is missing or fails."""
from __future__ import annotations

import re

from video_ads.config import SETTINGS
from video_ads.content.rules import (
    ANGLES,
    BODY_SPECS,
    body_specs,
    NEGATIVE_PROMPT,
    TTS_MAX_WORDS,
    TTS_MIN_WORDS,
    _normalize,
    _script_words,
    body_count,
)


ADULT_HOOK_PEOPLE = {5: "woman in her late 30s", 6: "two friends in their 30s"}  # replace the child and family
HOOK_PEOPLE = ["woman in her late 20s", "man in his early 30s", "woman in her mid 40s", "man in his late 50s",
               "woman in her early 60s", "child around 10 with an adult nearby", "mother and father with two children",
               "man in his mid 40s"]

HOOK_PLACES = ["bright home kitchen", "modern bathroom", "sunny backyard", "city park", "cozy living room",
               "safe parked car interior", "bedroom", "outdoor terrace", "garden", "small home office"]

HOOK_ACTIONS = ["operates one main feature once", "shows one practical feature while using it",
                "presses one control and reacts naturally", "uses the product with one steady hand motion",
                "holds and demonstrates the product once", "lifts the product toward the camera and shows one function",
                "turns the product slowly to reveal one feature", "adjusts one part of the product with calm hands",
                "places the product on a surface and uses it once", "smiles and uses one feature while looking at it"]

CAMERAS = ["subtle handheld camera motion", "steady locked framing", "very slow gentle push-in",
           "soft natural handheld sway", "calm static framing with tiny handheld drift", "stable eye-level framing",
           "slightly lowered steady framing", "relaxed steady shoulder-height framing",
           "smooth stable framing with minimal sway", "quiet fixed framing with soft stabilization",
           "gentle stable framing at chest height"]

EXPRESSIONS = ["natural curious expression", "relaxed satisfied expression", "focused calm expression",
               "pleasantly surprised expression", "confident easy expression", "attentive friendly expression",
               "warm genuine smile", "thoughtful interested look", "cheerful relaxed look"]

PACES = ["at an unhurried pace", "with calm deliberate timing", "in one smooth gesture",
         "with a relaxed natural rhythm", "at a gentle steady tempo", "in a single easy motion",
         "with quiet deliberate control"]

CLOTHES = ["wearing a soft blue sweater", "wearing a light cotton shirt", "wearing a casual grey hoodie",
           "wearing a warm beige cardigan", "wearing a simple white t-shirt", "wearing a green casual jacket",
           "wearing a denim shirt"]

LIGHTS = ["soft morning light", "warm afternoon light", "bright midday daylight", "gentle evening light",
          "overcast soft light", "golden hour sunlight", "clean window light", "soft diffused indoor light",
          "fresh bright daylight", "cozy warm lamp light", "even natural daylight"]

# English TTS building blocks (no numbers, no absolute/high-risk wording: they must pass content.claims).
TTS_OPENERS = [
    "I was looking for a simpler option for my daily routine, so I tried {name}.",
    "I discovered {name} and was surprised by how easy it is to use.",
    "I use {name} to get things done faster, without extra steps.",
    "When I looked more closely at {name}, I wanted to understand what you get for your money.",
    "I was not convinced at first, but I gave {name} a chance and tried it in my daily routine.",
    "Here is what using {name} looks like in everyday life, step by step.",
    "{name} caught my attention, so I wanted to see what it was all about.",
    "If you are considering {name}, here is what I liked about it.",
]

TTS_MIDDLES = [
    "It seems practical and easy to understand from the very first use.",
    "I like that it clearly shows how to use it and how it can help.",
    "It seems designed for everyday use, without unnecessary complications.",
]

TTS_CLOSERS = [
    "Check the details and see if it is right for you.",
    "Read the full description and decide whether it meets your needs.",
    "Take a look at the product page before making a decision.",
]

TTS_FILLERS = [
    "Compare it with what you need before making a choice.",
    "Review the details and think about how you would use it.",
    "That way, you can make an informed decision without rushing.",
    "Think about where and when you would use it.",
    "Take a moment to see what you think.",
    "It is worth a look.",  # short, for scripts that are only a word or two below the minimum
]
MAX_DESCRIPTION_WORDS = 12


def _short_name(title: str, max_words: int = 6) -> str:
    """Product name for prompts/spoken script: text before the first separator, at most `max_words` words."""
    head = re.split(r"\s[|\-–—:]\s|[|,;]", title or "", maxsplit=1)[0].strip() or (title or "").strip()
    return " ".join(head.split()[:max_words]) or "the product"

_DANGLING = {"cu", "și", "si", "de", "pentru", "în", "in", "la", "sau", "al", "a", "ale", "din", "pe", "un", "o",
             "cea", "cel", "să", "se", "care", "ce", "iar", "dar", "the", "and", "or", "of", "with", "for", "to", "an"}


def _clean_tail(words):
    """Drop trailing connectors so a truncated description does not end mid-phrase ('... uz casnic, cu')."""
    words = list(words)
    while words and words[-1].lower().strip(".,;:!?") in _DANGLING:
        words.pop()
    return words


def _description_clause(desc: str) -> str:
    """Whole leading clauses of the description; '' if even the first one is too long to say."""
    kept, used = [], 0
    for clause in re.split(r"(?<=[.!?;,])\s+", desc.strip()):
        used += len(clause.split())
        if used > MAX_DESCRIPTION_WORDS:
            break
        kept.append(clause)
    return " ".join(_clean_tail(" ".join(kept).split())).rstrip(".,;:!?")


def _fit_script(i: int, name: str, desc: str) -> str:
    """English script for ad `i`, padded or shortened by whole sentences to fit the voice window."""
    opener = TTS_OPENERS[i % len(TTS_OPENERS)].format(name=name)
    middle = TTS_MIDDLES[(i // len(TTS_OPENERS)) % len(TTS_MIDDLES)]
    closer = TTS_CLOSERS[(i // 2 + i // len(TTS_OPENERS)) % len(TTS_CLOSERS)]
    clause = _description_clause(desc)
    described = f"From the product description: {clause}." if clause else ""
    join = lambda *parts: " ".join(p for p in parts if p)
    if _script_words(join(opener, described, middle, closer)) > TTS_MAX_WORDS:
        described = ""
    if _script_words(join(opener, described, middle, closer)) > TTS_MAX_WORDS:
        middle = ""
    text = join(opener, described, middle, closer)
    for filler in TTS_FILLERS:
        if _script_words(text) >= TTS_MIN_WORDS:
            break
        if _script_words(join(text, filler)) <= TTS_MAX_WORDS:
            text = join(text, filler)
    return re.sub(r"\s+", " ", text).strip()


def _person(k: int) -> str:
    k %= len(HOOK_PEOPLE)
    return HOOK_PEOPLE[k] if SETTINGS.allow_minors else ADULT_HOOK_PEOPLE.get(k, HOOK_PEOPLE[k])


def build_fallback_package(product, trends, n, variant: int = 0):
    """Deterministic package that satisfies validate_package/package_qa for every n in 1..20.

    `variant` rotates the slot tables so a regenerated item differs from the current one.
    """
    product = product or {}
    title = (product.get("title") or "").strip()
    # Prompts use a short label: a 20-word store title repeated in every prompt made all prompts look alike
    # to diversity_qa. The full title/URL still travels in the product lock and the supplied reference image.
    name = _short_name(title, 6) if title else "the product"
    desc = (product.get("description") or "").strip()
    v = int(variant or 0)

    hooks = []
    for i in range(n):
        k = i + v
        hooks.append({
            "id": f"HOOK_{i + 1:02d}", "marketing_angle": ANGLES[k % len(ANGLES)],
            "image_prompt": (
                f"Photorealistic UGC start frame, {_person(k % len(HOOK_PEOPLE))} {CLOTHES[k % len(CLOTHES)]} "
                f"in a {HOOK_PLACES[k % len(HOOK_PLACES)]}, actively using {name}; product is the clear visual "
                f"priority in the foreground, natural skin and clothing, authentic smartphone camera, "
                f"{LIGHTS[k % len(LIGHTS)]}, eye-level angle, shallow depth of field, vertical {SETTINGS.aspect} composition, "
                f"no text or watermark."),
            "video_prompt": (
                f"5-second photorealistic continuation from the exact start frame. Perform only one simple fluid "
                f"action: {HOOK_ACTIONS[k % len(HOOK_ACTIONS)]} {PACES[k % len(PACES)]}. Keep {name} clearly "
                f"visible and consistent, "
                f"{CAMERAS[k % len(CAMERAS)]}, {EXPRESSIONS[k % len(EXPRESSIONS)]}, no cuts, no second action, "
                f"no sudden movement."),
        })

    bodies = []
    for i in range(body_count(n)):
        k = i + v
        typ, subject, place, action = body_specs()[k % len(BODY_SPECS)]
        bodies.append({
            "id": f"BODY_{i + 1:02d}", "type": typ,
            "image_prompt": (
                f"Photorealistic UGC start frame, {subject} {CLOTHES[k % len(CLOTHES)]} in a {place}, "
                f"actively using {name}. Product must be fully visible and never background decoration; realistic "
                f"hands and face, {LIGHTS[k % len(LIGHTS)]}, smartphone photography, vertical {SETTINGS.aspect}, no text or watermark."),
            "video_prompt": (
                f"5-second continuation. Perform only this single action: {action}. Preserve product identity and "
                f"shape, natural human motion, {CAMERAS[k % len(CAMERAS)]}, no cuts, no extra actions."),
        })

    spoken_name = name if title else "produsul"
    scripts = [{"id": f"TTS_{i + 1:02d}", "ad": i + 1, "marketing_angle": ANGLES[(i + v) % len(ANGLES)],
                "script": _fit_script(i + v, spoken_name, desc)} for i in range(n)]
    return _normalize({"hooks": hooks, "body_pool": bodies, "negative_prompt": NEGATIVE_PROMPT,
                       "tts_scripts": scripts, "body_count": len(bodies), "source": "deterministic fallback",
                       "trend_context": trends})
