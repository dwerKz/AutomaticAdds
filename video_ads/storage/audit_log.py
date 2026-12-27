"""Append-only JSON-lines audit log."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path


_lock = threading.Lock()


def log_event(path, event, /, **data):  # positional-only: a keyword named `event` lands in **data
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    # `data` is spread first so a caller-supplied key named "event"/"ts" cannot raise a duplicate-argument
    # TypeError or overwrite the real values.
    row = {**data, "ts": time.time(), "event": event}
    line = json.dumps(row, ensure_ascii=False, default=str) + "\n"
    with _lock, p.open("a", encoding="utf-8") as f:
        f.write(line)
