"""The Observability port (spec Section 17)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class Alert:
    id: str
    policy: str
    service: str
    environment: str
    condition: str
    started_at: str
    summary: str = ""
    revision: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    ack_id: str | None = None


class Observability(Protocol):
    name: str

    def pull_alerts(self, max_messages: int = 20) -> list[Alert]: ...
    def ack(self, alert: Alert) -> None: ...
    def logs(self, service: str, environment: str, start: str, end: str) -> str: ...
    def revision_sha(self, service: str, environment: str, revision: str | None) -> str | None: ...
