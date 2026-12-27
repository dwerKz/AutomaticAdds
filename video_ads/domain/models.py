from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Asset:
    id: str
    kind: str
    path: str = ""
    url: str = ""
    status: str = "pending"
    score: float = 0.0
    qa: dict[str, Any] = field(default_factory=dict)

@dataclass
class Ad:
    id: str
    hook_id: str
    body_ids: list[str]
    tts_id: str
    angle: str
    assets: list[str] = field(default_factory=list)
    status: str = "draft"
    score: float = 0.0

@dataclass
class Campaign:
    id: str
    product: dict[str, Any]
    hooks: list[dict[str, Any]]
    body_pool: list[dict[str, Any]]
    scripts: list[dict[str, Any]]
    ads: list[Ad] = field(default_factory=list)
    assets: dict[str, Asset] = field(default_factory=dict)
    qa: dict[str, Any] = field(default_factory=dict)

    def to_dict(self):
        return asdict(self)
