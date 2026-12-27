"""SRT subtitle generation."""
from __future__ import annotations

import re
from pathlib import Path


def _ts(seconds: float) -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    ms %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def make_srt_text(text: str, duration=5.0, words_per_caption: int = 6) -> str:
    """Return SRT content spreading the words evenly over `duration` seconds ('' if there are no words)."""
    words = re.findall(r"\S+", (text or "").strip())
    duration = float(duration or 0)
    if not words or duration <= 0:
        return ""
    chunks = [words[i:i + words_per_caption] for i in range(0, len(words), words_per_caption)]
    step = duration / len(chunks)
    lines = []
    for i, c in enumerate(chunks):
        a, b = i * step, min(duration, (i + 1) * step)
        lines += [str(i + 1), f"{_ts(a)} --> {_ts(b)}", " ".join(c), ""]
    return "\n".join(lines)


def make_srt(text: str, duration=5.0, out_path="captions.srt"):
    """Write the captions to `out_path` and return the path ('' when there is nothing to write)."""
    content = make_srt_text(text, duration)
    if not content:
        return ""
    p = Path(out_path)
    p.write_text(content, encoding="utf-8")
    return str(p)


def srt_from_cues(cues) -> str:
    """SRT content for (start, end, text) cues, matching the burned-in captions."""
    lines = []
    for number, (start, end, text) in enumerate(cues, 1):
        lines += [str(number), f"{_ts(start)} --> {_ts(end)}", text, ""]
    return "\n".join(lines)
