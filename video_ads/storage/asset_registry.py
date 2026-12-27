"""Registry of generated assets (thread-safe; the orchestrator registers from worker threads)."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path

from video_ads.files import safe_filename


_write_locks: dict[str, threading.RLock] = {}


def cache_id(asset_id: str, idempotency_key: str) -> str:
    """One record per asset AND inputs, so another campaign never overwrites a paid asset."""
    return f"{asset_id}--{idempotency_key[:16]}"


class AssetRegistry:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "asset_registry.json"
        self._lock = _write_locks.setdefault(str(self.path.resolve()), threading.RLock())
        self.data = self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            return loaded if isinstance(loaded, dict) else {}
        except (OSError, ValueError):
            # Corrupted registry: keep a copy for inspection and start clean instead of crashing the app.
            try:
                self.path.replace(self.path.with_suffix(".corrupt.json"))
            except OSError:
                pass
            return {}

    @staticmethod
    def sha256(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    def register(self, *, asset_id, kind, data=None, source_url="", prompt="", provider="", model="",
                 status="pending", qa=None, meta=None):
        digest = self.sha256(data) if data is not None else ""
        with self._lock:
            self.data.update(self._load())  # keep what other registry instances wrote meanwhile
            rec = dict(self.data.get(asset_id, {}))
            rec.update({
                "id": asset_id, "kind": kind, "sha256": digest or rec.get("sha256", ""),  # status changes keep the file "source_url": source_url, "prompt": prompt,
                "provider": provider, "model": model, "status": status,
                "qa": qa or rec.get("qa", {}), "meta": meta or rec.get("meta", {}),
                "updated_at": time.time(),
            })
            if data is not None:
                ext = safe_filename(str((meta or {}).get("extension", "bin")).lstrip(".")) or "bin"
                out = self.root / f"{safe_filename(asset_id)}.{ext}"
                if not out.exists() or self.sha256(out.read_bytes()) != digest:
                    out.write_bytes(data)
                rec["path"] = str(out)
            self.data[asset_id] = rec
            self.flush()
            return rec

    def _media_files(self):
        return [p for p in self.root.iterdir() if p.is_file() and not p.name.startswith("asset_registry.")]

    def usage(self) -> tuple[int, int]:
        """(number of cached media files, their total size in bytes)."""
        files = self._media_files()
        return len(files), sum(p.stat().st_size for p in files)

    def prune(self, older_than_days: float) -> tuple[int, int]:
        """Delete cached media older than the given age. Deleted media is paid again if it is needed again."""
        cutoff = time.time() - older_than_days * 86400
        with self._lock:
            self.data.update(self._load())
            old = {key for key, rec in self.data.items() if rec.get("updated_at", 0) <= cutoff}
            keep = {Path(rec.get("path", "")).name for key, rec in self.data.items() if key not in old}
            doomed = {Path(self.data[key].get("path", "")).name for key in old} - keep
            removed = size = 0
            for path in self._media_files():
                if path.name in doomed or (path.name not in keep and path.stat().st_mtime <= cutoff):
                    size += path.stat().st_size
                    path.unlink()
                    removed += 1
            for key in old:
                del self.data[key]
            self.flush()
        return removed, size

    def get(self, asset_id):
        with self._lock:
            return self.data.get(asset_id)

    def flush(self):
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            os.replace(tmp, self.path)  # atomic: a crash can never leave a half-written registry

    def dedupe(self, data: bytes):
        digest = self.sha256(data)
        with self._lock:
            return next((r for r in self.data.values() if r.get("sha256") == digest), None)
