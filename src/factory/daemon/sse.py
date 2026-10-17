"""The live feed over Server-Sent Events (spec Section 19.4)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

from factory.container import Container

KEEPALIVE_S = 15
RETRY_MS = 2000


def _event(row: dict[str, Any]) -> dict[str, Any]:
    payload = {"id": row["id"], "run_id": row["run_id"], "node_id": row["node_id"], "kind": row["kind"],
               "payload": row["payload"], "created_at": row["created_at"].isoformat()
               if hasattr(row["created_at"], "isoformat") else row["created_at"]}
    return {"id": str(row["id"]), "event": row["kind"], "data": json.dumps(payload, default=str)}


async def stream(cont: Container, run_id: str | None, after: int) -> AsyncIterator[dict[str, Any]]:
    """Subscribe first, replay stored rows after `after`, then stream live, dropping IDs already sent."""
    storage = cont.storage
    sub = cont.events.subscribe()
    last = after if after >= 0 else await asyncio.to_thread(storage.events.max_id)  # after=-1: live only
    try:
        yield {"retry": RETRY_MS, "comment": "connected"}
        while True:
            rows = await asyncio.to_thread(storage.events.list, run_id, last, 500)
            for row in rows:
                last = max(last, row["id"])
                yield _event(row)
            if len(rows) < 500:
                break
        while True:
            event_id = await sub.get(timeout=KEEPALIVE_S)
            if event_id is None:
                yield {"comment": "keepalive"}
                continue
            if event_id <= last:
                continue
            rows = await asyncio.to_thread(storage.events.list, run_id, last, 500)
            for row in rows:
                if row["id"] > last:
                    last = row["id"]
                    yield _event(row)
    finally:
        sub.close()
