"""Makes a voice-over fit the ad: small time-stretch first, then a shorter or longer script."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from video_ads.content.fallback_templates import TTS_FILLERS
from video_ads.media.assembly import _atempo_chain
from video_ads.media.probe import ffmpeg_exe
from video_ads.quality.audio import voice_audio_qa

MIN_TEMPO, MAX_TEMPO = 0.87, 1.15  # beyond this the voice no longer sounds natural
MAX_TEXT_FIXES = 2


def fit_voice(data: bytes, extension: str, target_seconds: float, final_speed: float, workdir, name: str):
    """Return (audio bytes, extension, QA). Stretching is local and free; the text stays untouched."""
    source = Path(workdir) / f"{name}{extension}"
    source.write_bytes(data)
    qa = voice_audio_qa(str(source), target_seconds=target_seconds, final_speed=final_speed)
    if qa["pass"] or qa["raw_seconds"] <= 0:
        return data, extension, qa
    low, high = (limit * final_speed for limit in qa["allowed"])
    # aim slightly inside the window: after the speed-up the voice ends just before the picture does
    wanted = low + 0.3 if qa["raw_seconds"] < low else target_seconds * final_speed - 0.15
    tempo = qa["raw_seconds"] / wanted
    if not MIN_TEMPO <= tempo <= MAX_TEMPO:
        return data, extension, qa
    stretched = Path(workdir) / f"{name}_fit.wav"
    subprocess.run([ffmpeg_exe(), "-y", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(source),
                    "-af", _atempo_chain(tempo), "-c:a", "pcm_s16le", str(stretched)], check=True, timeout=120)
    fitted = voice_audio_qa(str(stretched), target_seconds=target_seconds, final_speed=final_speed)
    fitted["tempo"] = round(tempo, 3)
    return stretched.read_bytes(), ".wav", fitted


def adjust_script(text: str, too_short: bool) -> str | None:
    """Add a claim-free sentence, or drop one before the call to action. None when nothing can change."""
    if too_short:
        extra = next((f for f in TTS_FILLERS if f not in text), None)
        return f"{text} {extra}" if extra else None
    for filler in reversed(TTS_FILLERS):  # padding goes first
        if filler in text:
            return re.sub(r"\s+", " ", text.replace(filler, "")).strip()
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    if len(sentences) < 3:
        return None
    del sentences[-2]
    return " ".join(sentences)
