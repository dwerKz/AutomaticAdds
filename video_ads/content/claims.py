"""Guards against unsupported marketing claims in TTS scripts."""
from __future__ import annotations

import re


# `(?<!\w)100\s*%` also matches at the end of a sentence (a `\b` after '%' would not).
HIGH_RISK_PATTERNS = (
    r"(?<!\w)100\s*%",
    r"\bgarantat(?:ă|a)?\b",
    r"\bgarantie de rezultat\b",
    r"\bvindec(?:ă|a|ează)\b",
    r"\btrateaz(?:ă|a|ează)\b",
    r"\belimin(?:ă|a) definitiv\b",
    r"\bcel mai bun\b",
    r"\bnr\.?\s*1\b",
    r"\bfără niciun risc\b",
    r"\bgarant(?:at|ă|a)\b",
)
ABSOLUTE_WORDS = ("mereu", "întotdeauna", "singurul", "perfect", "imposibil", "fără efort", "fără risc")

_SOURCE_KEYS = ("title", "description", "features", "benefits", "specifications", "facts")
_NUMBER_RE = re.compile(r"(?<![\w.,])\d+(?:[.,]\d+)?\s*%?")


def source_text(product) -> str:
    product = product or {}
    return " ".join(str(product.get(k, "")) for k in _SOURCE_KEYS if product.get(k)).lower()


def _numbers(text) -> set:
    """Numbers found in `text`, normalised ('50 %' == '50%', '2,5' == '2.5', no trailing spaces)."""
    return {re.sub(r"\s+", "", m).replace(",", ".") for m in _NUMBER_RE.findall(text or "")}


def validate_claims(text, product):
    src = source_text(product)
    t = (text or "").lower()
    issues = []
    supported = _numbers(src)
    for n in sorted(_numbers(t)):
        if n not in supported:
            issues.append(f"unsupported numeric claim: {n}")
    for p in HIGH_RISK_PATTERNS:
        m = re.search(p, t, re.I)
        if m and not re.search(p, src, re.I):
            issues.append(f"unsupported absolute/high-risk claim: {m.group(0)}")
    for w in ABSOLUTE_WORDS:
        if re.search(r"\b" + re.escape(w) + r"\b", t) and w not in src:
            issues.append(f"unsupported absolute claim: {w}")
    issues = list(dict.fromkeys(issues))  # two overlapping patterns can report the same word twice
    return {"pass": not issues, "issues": issues, "source_excerpt": src[:700]}


def package_claims_qa(package, product):
    rows = [
        {"id": s.get("id"), **validate_claims(s.get("script", ""), product)}
        for s in package.get("tts_scripts", package.get("scripts", []))
    ]
    return {
        "pass": all(x["pass"] for x in rows),
        "scripts": rows,
        "issues": [f"{x['id']}: {i}" for x in rows for i in x["issues"]],
    }
