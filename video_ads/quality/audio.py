"""Audio QA (duration of the generated TTS against the length of the assembled ad)."""
from __future__ import annotations

from video_ads.media.probe import media_duration


def audio_duration(path) -> float:
    """Duration in seconds (0.0 when unreadable). Works without ffprobe."""
    return media_duration(path)


def voice_audio_qa(path, target_seconds, final_speed=1.5, short_tolerance=0.6, long_tolerance=0.1):
    """Check that the TTS, after being sped up by `final_speed`, fits the ad of `target_seconds`.

    `final_speed` is the speed-up that will still be applied at assembly (see
    Settings.assembly_audio_speed), not necessarily 1.5.
    """
    raw = audio_duration(path)
    final = raw / final_speed if final_speed else raw
    low, high = target_seconds - short_tolerance, target_seconds + long_tolerance
    ok = raw > 0 and low <= final <= high
    result = {"pass": ok, "raw_seconds": round(raw, 3), "final_seconds": round(final, 3),
              "target_seconds": round(target_seconds, 3), "allowed": [round(low, 3), round(high, 3)],
              "final_speed": final_speed}
    if raw <= 0:
        result["error"] = "could not read the audio duration"
    return result
