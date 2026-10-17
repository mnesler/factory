"""The EventBus port: publish/subscribe of committed run_events IDs."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Protocol


class Subscription(Protocol):
    def __aiter__(self) -> AsyncIterator[int]: ...
    async def get(self, timeout: float | None = None) -> int | None: ...
    def close(self) -> None: ...


class EventBus(Protocol):
    def publish(self, event_id: int) -> None: ...
    def subscribe(self) -> Subscription: ...
