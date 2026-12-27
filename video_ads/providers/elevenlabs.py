"""Voice-over with ElevenLabs: the reference voice is cloned once, then speaks every script."""
from __future__ import annotations

import base64
import threading
from pathlib import Path

import requests

from video_ads.config import SETTINGS
from video_ads.files import safe_filename, sha256_bytes
from video_ads.retry import never_connected, retry_after_hint
from video_ads.storage.database import forget_voice, get_voice, save_voice

BASE = "https://api.elevenlabs.io/v1"
_clone_lock = threading.Lock()  # parallel scripts must not clone the same voice several times


class ElevenLabsError(RuntimeError):
    def __init__(self, message, status_code=None, not_sent=False, retry_after=None):
        super().__init__(message)
        self.status_code = status_code
        self.not_sent = not_sent
        self.retry_after = retry_after


class ElevenLabsVoice:
    def __init__(self):
        self.key = SETTINGS.elevenlabs_api_key
        self.model_id = SETTINGS.elevenlabs_model
        # part of the audio cache key: another model or voice means new audio
        self.model = f"elevenlabs:{self.model_id}:{SETTINGS.elevenlabs_voice_id}"

    def _post(self, path: str, **kwargs):
        try:
            reply = requests.post(f"{BASE}/{path}", headers={"xi-api-key": self.key}, timeout=180, **kwargs)
        except requests.RequestException as e:
            raise ElevenLabsError(f"ElevenLabs network error: {type(e).__name__}", not_sent=never_connected(e)) from None
        if not reply.ok:
            detail = reply.text[:300].replace(self.key, "***")
            raise ElevenLabsError(f"ElevenLabs HTTP {reply.status_code}: {detail}", status_code=reply.status_code,
                                  retry_after=retry_after_hint(reply.headers, reply.text))
        return reply

    def _voice_id(self, reference_audio_path: str) -> tuple[str, str | None]:
        """(voice id, hash of the sample it was cloned from - None for a voice chosen in .env)."""
        if SETTINGS.elevenlabs_voice_id:
            return SETTINGS.elevenlabs_voice_id, None
        data = Path(reference_audio_path).read_bytes()
        sample = sha256_bytes(data)
        with _clone_lock:
            voice_id = get_voice(sample)
            if not voice_id:
                name = safe_filename(Path(reference_audio_path).name)
                reply = self._post("voices/add", data={"name": f"video-ads-{sample[:12]}"},
                                   files=[("files", (name, data))])
                voice_id = reply.json()["voice_id"]
                save_voice(sample, voice_id)
        return voice_id, sample

    def generate_voice(self, text: str, reference_audio_path: str) -> dict:
        speed = min(1.2, max(0.7, float(SETTINGS.tts_generation_speed)))  # the range the API accepts
        for attempt in (1, 2):
            voice_id, sample = self._voice_id(reference_audio_path)
            try:
                reply = self._post(f"text-to-speech/{voice_id}", params={"output_format": "mp3_44100_128"},
                                   json={"text": text, "model_id": self.model_id, "voice_settings": {"speed": speed}})
                return {"base64": base64.b64encode(reply.content).decode()}
            except ElevenLabsError as e:
                gone = e.status_code == 404 or "voice_not_found" in str(e)
                if attempt == 1 and sample and gone:
                    forget_voice(sample)  # deleted in the ElevenLabs account: clone it again
                    continue
                raise
