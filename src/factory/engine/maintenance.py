"""Periodic maintenance: the orphan-blob sweep (spec Section 18.3)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from dbos import DBOS

from factory.engine.runtime import blocking, c

HASH = re.compile(r'"(?:blob|checkpoint)": "([0-9a-f]{64})"')
MIN_AGE_S = 3600


def sweep() -> int:
    import json

    storage = c().storage
    referenced: set[str] = set()
    after = 0
    while True:
        rows = storage.events.list(None, after, 5000)
        if not rows:
            break
        for r in rows:
            referenced.update(HASH.findall(json.dumps(r["payload"])))
        after = rows[-1]["id"]
    return storage.blobs.sweep(referenced, MIN_AGE_S)


@DBOS.step()
async def sweep_blobs() -> int:
    return await blocking(sweep)


@DBOS.workflow()
async def blob_sweep_scheduled(scheduled_at: datetime, context: Any) -> None:
    await sweep_blobs()
