"""Image, video and voice providers: Gemini or a custom HTTP endpoint."""
from __future__ import annotations

import base64

from video_ads.config import SETTINGS
from video_ads.providers.http import HttpJsonClient, _setting, b64


def media_providers_configured() -> dict:
    """Which parts of the automatic media pipeline can run with the current configuration."""
    gemini = bool(SETTINGS.gemini_api_key)
    return {
        "image": gemini or bool(_setting("NANO_BANANA_API_URL")),
        "video": gemini or bool(_setting("OMNI_FLASH_API_URL")),
        "tts": bool(SETTINGS.elevenlabs_api_key or _setting("TTS_API_URL")),
    }


class ImageProvider:
    def __init__(self):
        if SETTINGS.gemini_api_key:
            from video_ads.providers.gemini import GeminiImageClient

            self._gemini = GeminiImageClient()
            self.model = self._gemini.model
        else:
            self._gemini = None
            self._legacy = HttpJsonClient("NANO_BANANA_API_URL", "NANO_BANANA_API_KEY", "NANO_BANANA_MODEL")
            self.model = self._legacy.model

    def generate_image(self, prompt, source_image_path):
        if self._gemini:
            return self._gemini.generate_image(prompt, source_image_path)
        return self._legacy.generate_with_retry({
            "model": self._legacy.model, "prompt": prompt, "width": SETTINGS.width, "height": SETTINGS.height,
            "size": f"{SETTINGS.width}x{SETTINGS.height}", "aspect_ratio": SETTINGS.aspect,
            "reference_image_base64": b64(source_image_path)})


class VideoProvider:
    def __init__(self):
        if SETTINGS.gemini_api_key:
            from video_ads.providers.gemini import GeminiVideoClient

            self._gemini = GeminiVideoClient()
            self.model = self._gemini.model
        else:
            self._gemini = None
            self._legacy = HttpJsonClient("OMNI_FLASH_API_URL", "OMNI_FLASH_API_KEY", "OMNI_FLASH_MODEL")
            self.model = self._legacy.model

    def generate_video(self, image_reference, prompt, negative_prompt, previous_interaction_id=None, repair_reason=None):
        if self._gemini:
            if isinstance(image_reference, str):
                image_reference = base64.b64decode(image_reference.split(",", 1)[-1])
            return self._gemini.generate_video(image_reference, prompt, negative_prompt,
                                               previous_interaction_id=previous_interaction_id,
                                               repair_reason=repair_reason)
        if isinstance(image_reference, bytes):
            image_reference = base64.b64encode(image_reference).decode()
        if repair_reason:  # the legacy provider has no conversation state: the fix must travel inside the prompt
            from video_ads.content.repair import repair_prompt

            prompt = f"{prompt}\n{repair_prompt(repair_reason)}"
        return self._legacy.generate_with_retry({
            "model": self._legacy.model, "image_base64": image_reference, "prompt": prompt,
            "negative_prompt": negative_prompt, "duration": int(SETTINGS.duration),
            "duration_seconds": int(SETTINGS.duration), "width": SETTINGS.width, "height": SETTINGS.height,
            "resolution": f"{SETTINGS.width}x{SETTINGS.height}", "aspect_ratio": SETTINGS.aspect},
            timeout=600, poll_timeout=900)


class VoiceProvider(HttpJsonClient):
    def __init__(self):
        super().__init__("TTS_API_URL", "TTS_API_KEY", "TTS_MODEL")

    def generate_voice(self, text, reference_audio_path):
        return self.generate_with_retry({
            "model": self.model, "text": text, "speed": float(SETTINGS.tts_generation_speed), "language": "ro",
            "reference_audio_base64": b64(reference_audio_path)}, poll_timeout=600)


def voice_provider():
    """ElevenLabs when its key is set, otherwise the custom TTS endpoint."""
    if SETTINGS.elevenlabs_api_key:
        from video_ads.providers.elevenlabs import ElevenLabsVoice

        return ElevenLabsVoice()
    return VoiceProvider()
