"""Retry policy and idempotency keys."""
from __future__ import annotations

import hashlib
import re
import time


RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}

NON_RETRYABLE_STATUS = {400, 401, 403, 404, 422}

PAID_ATTEMPTS = 5
PAID_BASE_DELAY = 5.0  # waits 5, 10, 20, 40 s: enough to ride out a per-minute quota
MAX_DELAY = 120.0


def retry_after_hint(headers, body: str = "") -> float | None:
    """How long the server asks us to wait (Retry-After header, or Google's retryDelay)."""
    try:
        return float((headers or {}).get("Retry-After"))
    except (TypeError, ValueError):
        found = re.search(r'"retryDelay":\s*"(\d+(?:\.\d+)?)s"', body or "")
        return float(found[1]) if found else None


def idempotency_key(*parts):
    return hashlib.sha256("||".join(str(x) for x in parts).encode()).hexdigest()


def classify_http_error(exc):
    """Return 'retry' for transient failures (rate limit, 5xx, network), otherwise 'fail'.

    Looks at `exc.status_code` as well as `exc.response.status_code`; the Gemini/provider clients raise
    their own error types, which carry the status.
    """
    if getattr(exc, "retried", False):  # the client already used its own retry budget
        return "fail"
    if getattr(exc, "transient", False):  # network error / timeout wrapped by a client
        return "retry"
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if status in RETRYABLE_STATUS:
        return "retry"
    if status in NON_RETRYABLE_STATUS:
        return "fail"
    name = type(exc).__name__.lower()
    return "retry" if any(x in name for x in ("timeout", "connection", "temporarily")) else "fail"


def safe_to_resend(exc) -> bool:
    """True only when a paid request surely was not processed: never connected, rate limited or unavailable.

    A timeout or a 500 after sending may mean the work was done (and billed), so it is not repeated.
    """
    if getattr(exc, "retried", False):
        return False
    return bool(getattr(exc, "not_sent", False)) or getattr(exc, "status_code", None) in (429, 503)


def never_connected(error) -> bool:
    """Whether a requests exception happened before anything could reach the server."""
    text = str(error)
    return type(error).__name__ == "ConnectTimeout" or "NewConnectionError" in text or "NameResolutionError" in text


def retry_call(fn, attempts=3, base_delay=1.0, on_retry=None, should_retry=None):
    attempts = max(1, int(attempts))
    last = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:
            last = exc
            retryable = should_retry(exc) if should_retry else classify_http_error(exc) == "retry"
            if not retryable or i + 1 >= attempts:
                raise
            delay = min(getattr(exc, "retry_after", None) or base_delay * (2 ** i), MAX_DELAY)
            if on_retry:
                on_retry(i + 1, exc, delay)
            time.sleep(delay)
    raise last  # pragma: no cover - loop always returns or raises


def retry(fn, attempts=3, base_delay=1.0, retry_if=None, on_retry=None):
    attempts = max(1, int(attempts))
    last = None
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:
            last = e
            if retry_if and not retry_if(e):
                break
            if i + 1 < attempts:
                if on_retry:
                    on_retry(i + 1, e)
                time.sleep(base_delay * (2 ** i))
    raise last
