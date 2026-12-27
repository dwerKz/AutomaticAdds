"""Generic JSON-over-HTTP provider client."""
from __future__ import annotations

import base64
import os
import time
from urllib.parse import urljoin

import requests

from video_ads.config import SETTINGS
from video_ads.retry import (
    MAX_DELAY,
    PAID_ATTEMPTS,
    PAID_BASE_DELAY,
    RETRYABLE_STATUS,
    never_connected,
    retry_after_hint,
    safe_to_resend,
)


class ProviderError(RuntimeError):
    """Provider failure.

    status_code: HTTP status when there was one; transient: network-level failure (worth retrying);
    retried: the client already exhausted its own retry budget, so outer layers must not retry again.
    """

    def __init__(self, message, status_code=None, transient=False, retried=False, not_sent=False, retry_after=None):
        super().__init__(message)
        self.not_sent = not_sent
        self.retry_after = retry_after
        self.status_code = status_code
        self.transient = transient
        self.retried = retried


def b64(path):
    with open(path, "rb") as f:
        return base64.b64encode(f.read()).decode()


def _setting(env_name: str) -> str:
    """Value of a provider variable, read from Settings (which also loads .env), then the process environment."""
    value = getattr(SETTINGS, env_name.lower(), "") or os.getenv(env_name, "")
    return str(value).strip()


class HttpJsonClient:
    TERMINAL = {"succeeded", "completed", "done", "failed", "error", "cancelled", "canceled"}
    RUNNING = {"queued", "pending", "processing", "running", "in_progress"}
    FAILED = {"failed", "error", "cancelled", "canceled"}

    def __init__(self, url_env, key_env, model_env=None):
        self.url_env = url_env
        self.url = _setting(url_env)
        self.key = _setting(key_env)
        self.model = _setting(model_env) if model_env else ""
        self.session = requests.Session()

    def _headers(self):
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.key:
            h["Authorization"] = f"Bearer {self.key}"
        return h

    def _redact(self, text):
        text = str(text)
        return text.replace(self.key, "***") if self.key else text

    def post(self, payload, timeout=300):
        if not self.url:
            raise ProviderError(f"{self.url_env} is not configured.")
        try:
            r = self.session.post(self.url, json=payload, headers=self._headers(), timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as e:
            raise ProviderError(f"Provider network error: {self._redact(e)}", transient=True,
                                not_sent=never_connected(e)) from None
        except requests.RequestException as e:
            raise ProviderError(f"Provider request error: {self._redact(e)}") from None
        if not r.ok:
            raise ProviderError(f"HTTP {r.status_code}: {self._redact(r.text[:1000])}", status_code=r.status_code,
                                retry_after=retry_after_hint(getattr(r, "headers", None), r.text))
        try:
            return r.json()
        except ValueError as e:
            raise ProviderError(f"Provider returned non-JSON response: {e}")

    @staticmethod
    def extract_output(data):
        if isinstance(data, str) and data:
            return data
        if not isinstance(data, dict):
            return None
        for key in ("url", "image_url", "video_url", "audio_url", "download_url", "output_url", "uri", "base64"):
            val = data.get(key)
            if isinstance(val, str) and val:
                return val
        for key in ("data", "output", "result", "artifact"):
            val = data.get(key)
            if isinstance(val, dict):
                out = HttpJsonClient.extract_output(val)
                if out:
                    return out
            elif isinstance(val, list):
                for x in val:
                    out = HttpJsonClient.extract_output(x)
                    if out:
                        return out
        return None

    def wait_for_result(self, data, timeout=600, interval=2):
        if not isinstance(data, dict):
            raise ProviderError("Provider response must be JSON object.")
        status = str(data.get("status", "")).lower()
        output = self.extract_output(data)
        if output and status not in self.RUNNING:
            return data
        job_id = data.get("id") or data.get("job_id")
        if not job_id:
            return data
        poll_url = data.get("poll_url") or data.get("status_url") or urljoin(self.url.rstrip("/") + "/", str(job_id))
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                r = self.session.get(poll_url, headers=self._headers(), timeout=60)
            except (requests.Timeout, requests.ConnectionError):
                time.sleep(interval)  # transient network blip while polling: keep waiting until the deadline
                continue
            if not r.ok:
                if r.status_code in RETRYABLE_STATUS:
                    time.sleep(interval)
                    continue
                raise ProviderError(f"Polling HTTP {r.status_code}: {self._redact(r.text[:500])}", status_code=r.status_code)
            try:
                cur = r.json()
            except ValueError as e:
                raise ProviderError(f"Polling returned non-JSON response: {e}")
            st = str(cur.get("status", "")).lower()
            out = self.extract_output(cur)
            if st in self.FAILED:
                raise ProviderError(f"Provider job failed: {self._redact(cur)}")
            if out and st not in self.RUNNING:
                return cur
            if st in self.TERMINAL and not out:  # finished OK but nothing to download: do not poll until timeout
                raise ProviderError(f"Provider job {st} without any output: {self._redact(cur)}")
            time.sleep(interval)
        raise ProviderError("Provider job polling timed out.")

    def generate_with_retry(self, payload, *, timeout=300, poll_timeout=600, attempts=PAID_ATTEMPTS):
        """Submit and wait. Only the submission is retried, and only when the job surely was not created."""
        for i in range(max(1, attempts)):
            try:
                accepted = self.post(payload, timeout)
                break
            except ProviderError as e:
                if not safe_to_resend(e) or i + 1 >= attempts:
                    e.retried = True  # tell outer retry layers not to multiply the attempts
                    raise
                time.sleep(min(e.retry_after or PAID_BASE_DELAY * 2 ** i, MAX_DELAY))
        try:
            return self.wait_for_result(accepted, poll_timeout)
        except ProviderError as e:
            e.retried = True  # the job exists: submitting it again would be paid again
            raise
