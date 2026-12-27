"""Gemini Batch API client (https://ai.google.dev/gemini-api/docs/batch-api).

Inline batches are created with
    POST /v1beta/models/{model}:batchGenerateContent
    {"batch": {"display_name": ..., "input_config": {"requests": {"requests": [
        {"request": <GenerateContentRequest>, "metadata": {"key": <id>}}, ...]}}}}
The previous implementation posted an OpenAI-style payload (custom_id/method/url/body) to /batches,
which the Gemini API rejects."""
from __future__ import annotations

import base64
import time

from video_ads.config import SETTINGS

from video_ads.providers.gemini import GeminiError, _headers, _redact, _request


BASE = "https://generativelanguage.googleapis.com/v1beta"
DONE_STATES = ("JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED")


def _check(r, key, what):
    if not r.ok:
        raise GeminiError(f"Gemini batch {what} HTTP {r.status_code}: {_redact(r.text[:1500], key)}",
                             status_code=r.status_code)
    try:
        return r.json()
    except ValueError as e:
        raise GeminiError(f"Gemini batch {what} returned non-JSON: {e}") from None


def make_inline_request(key: str, prompt: str, *, image: bool = True, reference: bytes | None = None) -> dict:
    """Build one inline batch entry (GenerateContentRequest + metadata.key). `reference` is a JPEG photo."""
    parts = [{"text": prompt}]
    if reference:
        parts.insert(0, {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(reference).decode()}})
    request = {"contents": [{"role": "user", "parts": parts}]}
    if image:
        request["generationConfig"] = {"responseModalities": ["TEXT", "IMAGE"],
                                       "imageConfig": {"aspectRatio": SETTINGS.aspect}}
    return {"request": request, "metadata": {"key": str(key)}}


class GeminiBatchClient:
    def __init__(self, api_key, model):
        if not api_key:
            raise GeminiError("GEMINI_API_KEY is not configured.")
        self.key = api_key
        self.model = model

    def create_inline(self, requests_list, display_name="pipeline-video-ads"):
        if not requests_list:
            raise ValueError("requests_list is empty")
        payload = {"batch": {"display_name": display_name,
                             "input_config": {"requests": {"requests": list(requests_list)}}}}
        r = _request("POST", f"{BASE}/models/{self.model}:batchGenerateContent", self.key, timeout=120,
                     json=payload, headers=_headers(self.key))
        return _check(r, self.key, "create")

    def get(self, name):
        r = _request("GET", f"{BASE}/{name}", self.key, timeout=60, headers=_headers(self.key))
        return _check(r, self.key, "get")

    def cancel(self, name):
        r = _request("POST", f"{BASE}/{name}:cancel", self.key, timeout=60, headers=_headers(self.key))
        if not r.ok:
            raise GeminiError(f"Gemini batch cancel HTTP {r.status_code}: {_redact(r.text[:500], self.key)}",
                                 status_code=r.status_code)
        return True

    @staticmethod
    def state(data) -> str:
        state = str((data.get("metadata") or {}).get("state") or data.get("state") or "")
        return state.replace("BATCH_STATE_", "JOB_STATE_")  # REST answers BATCH_STATE_*, the SDKs JOB_STATE_*

    @staticmethod
    def is_done(state: str) -> bool:
        return state in DONE_STATES

    @staticmethod
    def inlined_responses(data) -> list:
        """The per-request results of a finished inline batch (empty list if none are present)."""
        for holder in (data.get("response") or {}, data.get("dest") or {}, (data.get("metadata") or {}).get("output") or {}):
            node = holder.get("inlinedResponses")
            if isinstance(node, dict):
                node = node.get("inlinedResponses")
            if isinstance(node, list):
                return node
        return []

    def wait(self, name, timeout=86400, interval=10):
        end = time.time() + timeout
        while time.time() < end:
            data = self.get(name)
            state = self.state(data)
            if state == "JOB_STATE_SUCCEEDED":
                return data
            if state in DONE_STATES:
                raise RuntimeError(f"Batch ended without success: {state}")
            time.sleep(interval)
        raise TimeoutError("Batch job timed out")
