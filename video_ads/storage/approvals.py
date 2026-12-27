"""Approval workflow stored in SQLite, scoped by campaign id."""
from __future__ import annotations

import time

from video_ads.storage.database import db


VALID_STATUSES = {"draft", "review", "approved", "rejected"}


class ApprovalStore:
    def __init__(self, path=None, scope: str = ""):
        # `path` is kept for backward compatibility; persistence is SQLite now.
        self.scope = str(scope or "")

    def _key(self, item_id) -> str:
        return f"{self.scope}:{item_id}" if self.scope else str(item_id)

    def set(self, item_id, status, user="admin", note=""):
        if status not in VALID_STATUSES:
            raise ValueError("Invalid approval status")
        with db() as c:
            c.execute(
                "INSERT OR REPLACE INTO approvals(item_id,status,user,note,updated_at) VALUES(?,?,?,?,?)",
                (self._key(item_id), status, user, note, time.time()),
            )

    def get(self, item_id) -> dict:
        with db() as c:
            r = c.execute(
                "SELECT status,user,note,updated_at FROM approvals WHERE item_id=?", (self._key(item_id),)
            ).fetchone()
        if not r:
            return {"status": "draft"}
        return {"status": r[0], "user": r[1], "note": r[2], "timestamp": r[3]}

    def is_approved(self, item_id, fingerprint: str | None) -> bool:
        """Approved, and still showing exactly what was approved (`fingerprint` is stored as the note)."""
        record = self.get(item_id)
        return bool(fingerprint) and record["status"] == "approved" and record.get("note") == fingerprint

    def all_approved(self, ids) -> bool:
        ids = list(ids)
        return bool(ids) and all(self.get(i)["status"] == "approved" for i in ids)

    def flush(self):  # kept for API compatibility
        pass
