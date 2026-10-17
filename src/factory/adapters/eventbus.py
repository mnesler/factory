"""The `in_process` EventBus adapter. Thread-safe: steps publish from any thread or loop."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator


class _Sub:
    def __init__(self, bus: InProcessEventBus):
        self.bus = bus
        self.loop = asyncio.get_running_loop()
        self.queue: asyncio.Queue[int] = asyncio.Queue()

    def _put(self, event_id: int) -> None:
        self.loop.call_soon_threadsafe(self.queue.put_nowait, event_id)

    async def get(self, timeout: float | None = None) -> int | None:
        try:
            return await asyncio.wait_for(self.queue.get(), timeout)
        except TimeoutError:
            return None

    async def __aiter__(self) -> AsyncIterator[int]:  # type: ignore[override]
        while True:
            yield await self.queue.get()

    def close(self) -> None:
        self.bus._remove(self)


class InProcessEventBus:
    def __init__(self) -> None:
        self._subs: list[_Sub] = []
        self._lock = threading.Lock()

    def publish(self, event_id: int) -> None:
        with self._lock:
            subs = list(self._subs)
        for s in subs:
            try:
                s._put(event_id)
            except RuntimeError:  # the subscriber's loop is closed
                self._remove(s)

    def subscribe(self) -> _Sub:
        sub = _Sub(self)
        with self._lock:
            self._subs.append(sub)
        return sub

    def _remove(self, sub: _Sub) -> None:
        with self._lock:
            if sub in self._subs:
                self._subs.remove(sub)
