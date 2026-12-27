"""Media probing that does not depend on `ffprobe`.

imageio-ffmpeg (the ffmpeg used by this project, also inside the Docker image) ships ONLY the ffmpeg binary.
The previous code derived an ffprobe path with `ffmpeg.replace('ffmpeg', 'ffprobe')`, which points to a file
that never exists, so every probe failed. Here a real `ffprobe` is used when it is installed, otherwise the
stream information printed by `ffmpeg -i` is parsed."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess


_DURATION_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VIDEO_RE = re.compile(r"Stream #\d+:\d+[^\n]*?: Video: [^\n]*?, (\d{2,5})x(\d{2,5})")
_AUDIO_RE = re.compile(r"Stream #\d+:\d+[^\n]*?: Audio:")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")
_TIME_RE = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")


def ffmpeg_exe() -> str:
    """Path of an ffmpeg binary: the one bundled with imageio-ffmpeg, else one on PATH."""
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        found = shutil.which("ffmpeg")
        if found:
            return found
        raise RuntimeError("ffmpeg not found: install imageio-ffmpeg (pip) or a system ffmpeg.")


def _hms(h, m, s) -> float:
    return int(h) * 3600 + int(m) * 60 + float(s)


def _empty() -> dict:
    return {"duration": 0.0, "video_duration": 0.0, "width": 0, "height": 0, "fps": 0.0,
            "has_video": False, "has_audio": False}


def _fraction(text) -> float:
    try:
        if "/" in str(text):
            a, b = str(text).split("/", 1)
            return float(a) / float(b) if float(b) else 0.0
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _probe_with_ffprobe(ffprobe: str, path: str, timeout: int) -> dict:
    p = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, check=True)
    data = json.loads(p.stdout.decode("utf-8", "ignore") or "{}")
    info = _empty()
    for s in data.get("streams", []):
        if s.get("codec_type") == "video" and not info["has_video"]:
            info.update(has_video=True, width=int(s.get("width") or 0), height=int(s.get("height") or 0),
                        fps=_fraction(s.get("avg_frame_rate") or s.get("r_frame_rate") or 0))
            try:
                info["video_duration"] = float(s.get("duration") or 0)
            except (TypeError, ValueError):
                pass
        elif s.get("codec_type") == "audio":
            info["has_audio"] = True
    try:
        info["duration"] = float((data.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        pass
    if not info["duration"]:
        info["duration"] = info["video_duration"]
    if info["has_video"] and not info["video_duration"]:
        info["video_duration"] = info["duration"]
    return info


def _measure_by_decoding(path: str, timeout: int) -> float:
    """Decode the whole file to the null muxer and read the last `time=` (for files without a Duration header)."""
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", path, "-f", "null", "-"],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    times = _TIME_RE.findall(p.stderr.decode("utf-8", "ignore"))
    return _hms(*times[-1]) if times else 0.0


def _probe_with_ffmpeg(path: str, timeout: int) -> dict:
    # `ffmpeg -i file` prints the stream table on stderr and exits non-zero (no output file): that is expected.
    p = subprocess.run([ffmpeg_exe(), "-hide_banner", "-nostdin", "-i", path],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    text = p.stderr.decode("utf-8", "ignore")
    info = _empty()
    m = _DURATION_RE.search(text)
    if m:
        info["duration"] = _hms(*m.groups())
    v = _VIDEO_RE.search(text)
    if v:
        info.update(has_video=True, width=int(v.group(1)), height=int(v.group(2)))
        line = text[v.start():text.find("\n", v.start())]
        f = _FPS_RE.search(line)
        if f:
            info["fps"] = float(f.group(1))
    info["has_audio"] = bool(_AUDIO_RE.search(text))
    if (info["has_video"] or info["has_audio"]) and info["duration"] <= 0:
        info["duration"] = _measure_by_decoding(path, timeout)
    if info["has_video"]:
        info["video_duration"] = info["duration"]
    return info


def probe_media(path, timeout: int = 60, use_ffprobe: bool = True) -> dict:
    """Return duration/size/fps/stream presence for an audio or video file.

    Keys: duration, video_duration, width, height, fps, has_video, has_audio.
    Raises FileNotFoundError for a missing file and ValueError when the file has no audio or video
    stream, so callers never mistake an unreadable file for a valid (empty) result.
    """
    path = str(path)
    if not os.path.isfile(path):
        raise FileNotFoundError(path)
    info = None
    ffprobe = shutil.which("ffprobe") if use_ffprobe else None
    if ffprobe:
        try:
            info = _probe_with_ffprobe(ffprobe, path, timeout)
        except Exception:
            info = None
    if info is None:
        info = _probe_with_ffmpeg(path, timeout)
    if not (info["has_audio"] or info["has_video"]):
        raise ValueError(f"no audio/video stream found in {path}")
    if info["duration"] <= 0:
        info["duration"] = _measure_by_decoding(path, timeout)
    return info


def media_duration(path) -> float:
    """Duration in seconds, or 0.0 when the file is missing/unreadable."""
    try:
        return float(probe_media(path)["duration"])
    except Exception:
        return 0.0
