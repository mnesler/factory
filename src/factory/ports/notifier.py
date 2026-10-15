"""The Notifier port (spec Section 19.5)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class Notification:
    kind: str  # escalation | run_complete
    run_id: str
    title: str
    body: str
    url: str = ""
    signal: str | None = None
    actions: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)


class Notifier(Protocol):
    def notify(self, n: Notification) -> None: ...
