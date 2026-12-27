"""Technical QA of generated images and videos."""
from __future__ import annotations

from video_ads.config import SETTINGS
from video_ads.media.probe import probe_media


def image_qa(path: str):
    try:
        from PIL import Image

        with Image.open(path) as im:
            w, h = im.size
        ok = (w == SETTINGS.width and h == SETTINGS.height)
        return {"pass": ok, "score": 100 if ok else 40, "width": w, "height": h,
                "ratio": w / h if h else 0, "expected": f"{SETTINGS.width}x{SETTINGS.height}"}
    except Exception as e:
        return {"pass": False, "score": 0, "error": str(e)}


def video_qa(path: str, expected_duration=5.0, tolerance=0.35, require_audio=False):
    """Technical QA of a video file (size, duration, optional audio track).

    Uses media_probe, which works with a real ffprobe *or* with the ffmpeg binary bundled in
    imageio-ffmpeg.
    """
    try:
        info = probe_media(path)
        if not info["has_video"]:
            return {"pass": False, "score": 0, "error": "No video stream"}
        d = float(info["video_duration"] or info["duration"])
        w, h = int(info["width"]), int(info["height"])
        audio = bool(info["has_audio"])
        ok = (abs(d - expected_duration) <= tolerance and w == SETTINGS.width and h == SETTINGS.height
              and (audio or not require_audio))
        return {"pass": ok, "score": 100 if ok else 45, "duration": round(d, 3), "width": w, "height": h,
                "audio": audio, "fps": round(float(info["fps"]), 3), "aspect_ratio": round(w / h, 4) if h else 0,
                "expected_duration": expected_duration}
    except Exception as e:
        return {"pass": False, "score": 0, "error": f"{type(e).__name__}: {e}"}
