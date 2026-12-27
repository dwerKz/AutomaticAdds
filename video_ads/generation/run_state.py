"""Persistent state of a generation run."""
from __future__ import annotations

import time
from dataclasses import dataclass

from video_ads.storage.database import db


STATES = (
    "INPUT", "PRODUCT_LOCK", "CREATIVE_PLAN", "PROMPT_QA", "IMAGE_GENERATION", "IMAGE_QA",
    "VIDEO_GENERATION", "VIDEO_QA", "TTS_GENERATION", "AUDIO_QA", "CLAIMS_QA", "PER_AD_QA",
    "ASSEMBLY", "MASTER_QA", "APPROVAL", "EXPORT", "FAILED",
)


@dataclass
class RunState:
    run_id: str
    campaign_id: str
    state: str = "INPUT"
    attempts: int = 0
    updated_at: float = 0.0
    error: str = ""


class RunStateStore:
    """Pipeline run states, persisted in SQLite (`path` is accepted for backward compatibility)."""

    def __init__(self, path=None):
        pass

    def get(self, run_id):
        with db() as c:
            r = c.execute(
                "SELECT run_id,campaign_id,state,attempts,error,updated_at FROM pipeline_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
        if not r:
            return None
        return {"run_id": r[0], "campaign_id": r[1], "state": r[2], "attempts": r[3], "error": r[4], "updated_at": r[5]}

    def set(self, run_id, campaign_id, state, attempts=0, error=""):
        if state not in STATES:
            raise ValueError(f"Invalid pipeline state: {state}")
        with db() as c:
            c.execute(
                "INSERT OR REPLACE INTO pipeline_runs(run_id,campaign_id,state,attempts,error,updated_at) VALUES(?,?,?,?,?,?)",
                (run_id, campaign_id, state, attempts, str(error)[:2000], time.time()),
            )
        return self.get(run_id)

    def resume_state(self, run_id):
        rec = self.get(run_id)
        return rec["state"] if rec else "INPUT"
