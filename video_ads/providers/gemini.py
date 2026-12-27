"""Gemini clients (Nano Banana image generation + Gemini Omni video) through the Interactions API."""
from __future__ import annotations

import base64
import time
import re
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

import requests

from video_ads.config import SETTINGS
from video_ads.retry import never_connected, retry_after_hint
from video_ads.media.probe import ffmpeg_exe


BASE = "https://generativelanguage.googleapis.com/v1beta"


class GeminiError(RuntimeError):
    """Gemini failure. `status_code` / `transient` drive the retry policy (see retry.classify_http_error)."""

    def __init__(self, message, status_code=None, transient=False, not_sent=False, retry_after=None):
        super().__init__(message)
        self.status_code = status_code
        self.transient = transient
        self.not_sent = not_sent
        self.retry_after = retry_after


def b64_file(path):
    return base64.b64encode(Path(path).read_bytes()).decode("utf-8")


def _headers(api_key):
    # The key goes in a header, not in `?key=`: exception messages contain the full URL.
    return {"Content-Type": "application/json", "x-goog-api-key": api_key}


def _redact(text, api_key):
    text = str(text)
    return text.replace(api_key, "***") if api_key else text


def _request(method, url, api_key, *, timeout, **kwargs):
    try:
        return requests.request(method, url, timeout=timeout, **kwargs)
    except (requests.Timeout, requests.ConnectionError) as e:
        raise GeminiError(f"Gemini network error: {_redact(e, api_key)}", transient=True,
                          not_sent=never_connected(e)) from None
    except requests.RequestException as e:
        raise GeminiError(f"Gemini request error: {_redact(e, api_key)}") from None


def _post_interaction(api_key, payload, timeout=900):
    r = _request("POST", f"{BASE}/interactions", api_key, timeout=timeout, json=payload, headers=_headers(api_key))
    if not r.ok:
        raise GeminiError(f"Gemini HTTP {r.status_code}: {_redact(r.text[:2000], api_key)}", status_code=r.status_code,
                          retry_after=retry_after_hint(getattr(r, "headers", None), r.text))
    try:
        return r.json()
    except ValueError as e:
        raise GeminiError(f"Gemini returned non-JSON response: {e}") from None


def _extract_step_media(data, media_type):
    for step in data.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for block in step.get("content", []):
            if block.get("type") == media_type and block.get("data"):
                return block["data"]
            if block.get("type") == media_type and block.get("uri"):
                return block["uri"]
    out = data.get("output_image") if media_type == "image" else data.get("output_video")
    if isinstance(out, dict):
        return out.get("data") or out.get("uri")
    return None


def _is_google_host(url):
    host = (urlparse(url).hostname or "").lower()
    return host == "googleapis.com" or host.endswith(".googleapis.com")


def _wait_until_active(api_key, file_id, timeout=600, interval=5):
    """A generated file can still be processing; downloading it too early fails."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            r = _request("GET", f"{BASE}/files/{file_id}", api_key, timeout=60, headers={"x-goog-api-key": api_key})
            state = r.json().get("state") if r.ok else None
        except (GeminiError, ValueError):
            state = "PROCESSING"
        if state == "FAILED":
            raise GeminiError(f"Gemini could not produce the file {file_id}.")
        if state != "PROCESSING":
            return
        time.sleep(interval)


def _download_uri(api_key, uri, timeout=900, attempts=5):
    # Gemini file URIs may be absolute download URLs or files/<id> resources.
    match = re.search(r"files/([^/:?]+)", uri)
    if uri.startswith("http"):
        url, params = uri, None
        # Only send the key to Google hosts (a signed storage URL needs none).
        headers = {"x-goog-api-key": api_key} if _is_google_host(uri) else {}
    else:
        url, params = f"{BASE}/files/{uri.split('/')[-1]}:download", {"alt": "media"}
        headers = {"x-goog-api-key": api_key}
    if match and (not uri.startswith("http") or _is_google_host(uri)):
        _wait_until_active(api_key, match.group(1))
    problem = None
    for attempt in range(attempts):
        try:
            r = _request("GET", url, api_key, timeout=timeout, headers=headers, params=params)
            if r.ok:
                return r.content
            problem = GeminiError(f"Gemini download HTTP {r.status_code}: {_redact(r.text[:1000], api_key)}",
                                  status_code=r.status_code)
        except GeminiError as e:
            problem = e
        if attempt + 1 < attempts:
            time.sleep(min(30, 2 ** attempt))
    raise problem


def _normalize_video(data):
    """Return `data` as exactly 5 s, W x H (default 1080x1350), 30 fps, yuv420p.

    Omni generates 9:16 / 16:9 while the pipeline needs 4:5, so the video is scaled and center-cropped.
    """
    w, h = SETTINGS.width, SETTINGS.height
    with tempfile.TemporaryDirectory() as td:
        src, dst = Path(td) / "src.mp4", Path(td) / "dst.mp4"
        src.write_bytes(data)
        if SETTINGS.video_fit == "pad":  # nothing is lost: the whole 9:16 frame over a blurred copy of itself
            fit = (f"split[a][b];[a]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=30:2[bg];"
                   f"[b]scale={w}:{h}:force_original_aspect_ratio=decrease:flags=lanczos[fg];"
                   "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p")
        else:
            fit = (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h},"
                   "setsar=1,format=yuv420p")
        cmd = [ffmpeg_exe(), "-y", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(src),
               "-t", f"{SETTINGS.duration:g}", "-vf", fit,
               "-r", "30", "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
               "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dst)]
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=240)
        if p.returncode != 0:
            raise GeminiError("Video normalization failed: " + p.stderr.decode(errors="ignore")[-2000:])
        return dst.read_bytes()


class GeminiImageClient:
    def __init__(self):
        self.key = SETTINGS.gemini_api_key
        self.model = SETTINGS.image_model
        if not self.key:
            raise GeminiError("GEMINI_API_KEY is not configured.")

    def generate_image(self, prompt, source_image_path):
        mime = "image/jpeg" if str(source_image_path).lower().endswith((".jpg", ".jpeg")) else "image/png"
        payload = {"model": self.model, "input": [
            {"type": "image", "data": b64_file(source_image_path), "mime_type": mime},
            {"type": "text", "text": prompt},
        ], "response_format": {"type": "image", "aspect_ratio": SETTINGS.aspect, "image_size": "2K"}}
        data = _post_interaction(self.key, payload)
        raw = _extract_step_media(data, "image")
        if not raw:
            raise GeminiError("Gemini returned no image output.")
        if raw.startswith("http") or raw.startswith("files/"):
            raw = base64.b64encode(_download_uri(self.key, raw)).decode()
        return {"base64": raw, "model": self.model, "provider": "gemini"}


class GeminiVideoClient:
    def __init__(self):
        self.key = SETTINGS.gemini_api_key
        self.model = SETTINGS.video_model
        if not self.key:
            raise GeminiError("GEMINI_API_KEY is not configured.")

    def generate_video(self, image_bytes, prompt, negative_prompt="", previous_interaction_id=None, repair_reason=None):
        image_b64 = base64.b64encode(image_bytes).decode()
        repair = ""
        if repair_reason:
            from video_ads.content.repair import repair_prompt

            repair = "\n" + repair_prompt(repair_reason)
        avoid = f"Avoid: {negative_prompt.strip()}" if (negative_prompt or "").strip() else ""
        framing = ("The frame is cropped to 4:5 afterwards: keep the product, faces and hands inside the central "
                   "area and leave the top and bottom 15% free of anything important. "
                   if SETTINGS.video_fit == "crop" and SETTINGS.aspect == "4:5" else "")
        full_prompt = (prompt.strip() + "\n\n"
                       "Single continuous unbroken shot, exactly one clear physical action, no scene cuts, no transitions, no time jumps. "
                       "Generate approximately 5 seconds. Keep the supplied product visually identical and clearly visible. "
                       "Do not generate spoken dialogue or music; external TTS is authoritative. "
                       + framing + avoid + repair).strip()
        payload = {"model": self.model, "input": [
            {"type": "image", "data": image_b64, "mime_type": "image/jpeg"},
            {"type": "text", "text": full_prompt},
        ], "response_format": {"type": "video", "delivery": "uri", "aspect_ratio": "9:16", "resolution": "1080p",
                             "duration": f"{SETTINGS.duration:g}s"},
            "generation_config": {"video_config": {"task": "image_to_video"}}}
        if previous_interaction_id:
            payload["previous_interaction_id"] = previous_interaction_id
            payload["input"] = full_prompt
        data = _post_interaction(self.key, payload, timeout=1200)
        raw = _extract_step_media(data, "video")
        if not raw:
            raise GeminiError("Gemini returned no video output.")
        if raw.startswith("http") or raw.startswith("files/"):
            raw_bytes = _download_uri(self.key, raw, timeout=1200)
        else:
            raw_bytes = base64.b64decode(raw)
        normalized = _normalize_video(raw_bytes)
        return {"base64": base64.b64encode(normalized).decode(), "model": self.model, "provider": "gemini",
                "interaction_id": data.get("id"), "delivery": "uri"}
