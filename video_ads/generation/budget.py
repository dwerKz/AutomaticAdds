"""Spending limit, counted per product across all runs."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from video_ads.config import SETTINGS
from video_ads.storage.database import db


def spent_for(scope: str) -> float:
    with db() as c:
        return float(c.execute("SELECT COALESCE(SUM(amount),0) FROM spend WHERE scope=?", (scope,)).fetchone()[0])


def reset_spent(scope: str) -> None:
    with db() as c:
        c.execute("DELETE FROM spend WHERE scope=?", (scope,))


class BudgetExceeded(RuntimeError):
    """Raised before a paid call that would pass the limit."""


@dataclass
class Budget:
    limit: float = 0.0
    spent: float = 0.0
    image_unit: float = 0.0
    video_unit: float = 0.0
    tts_unit: float = 0.0
    by_kind: dict = field(default_factory=lambda: {'image':0.0,'video':0.0,'tts':0.0,'other':0.0})

    _lock: object = field(default_factory=threading.Lock, repr=False, compare=False)

    scope: str = ""  # product the money is spent on; empty = not persisted

    @classmethod
    def from_settings(cls, scope: str = ""):
        return cls(limit=SETTINGS.budget_limit, image_unit=SETTINGS.cost_image, video_unit=SETTINGS.cost_video,
                   tts_unit=SETTINGS.cost_tts, scope=scope, spent=spent_for(scope) if scope else 0.0)

    def charge_call(self, kind):
        """Count one provider call of `kind` (image, video or tts); raises before the call if over the limit."""
        return self.charge(getattr(self, f"{kind}_unit"), kind)

    def estimate(self, images=0, videos=0, tts=0): return images*self.image_unit + videos*self.video_unit + tts*self.tts_unit
    def can_run(self, amount): return self.limit <= 0 or self.spent + amount <= self.limit
    def charge(self, amount, kind='other'):
        with self._lock:
            if not self.can_run(amount):
                raise BudgetExceeded(f'Campaign budget limit reached ({self.spent:g} spent of {self.limit:g}).')
            self.spent += amount
            self.by_kind[kind] = self.by_kind.get(kind, 0) + amount
            if self.scope and amount:
                with db() as c:
                    c.execute("INSERT INTO spend VALUES(?,?,?,?)", (self.scope, kind, amount, time.time()))
            return self.spent

    def snapshot(self): return {'limit':self.limit,'spent':self.spent,'remaining':max(0,self.limit-self.spent) if self.limit else None,'by_kind':self.by_kind}
