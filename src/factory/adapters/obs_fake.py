"""The `fake` Observability adapter: alerts, logs and revisions in a JSON file (tests and local demos)."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from factory.adapters import _flock
from factory.ports.observability import Alert


class FakeObservability:
    name = "fake"

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def persistent(cls, path: Path) -> FakeObservability:
        return cls(path)

    @contextmanager
    def _state(self, write: bool = True) -> Iterator[dict[str, Any]]:
        with open(str(self.path) + ".lock", "a+") as lf:
            _flock.lock_exclusive(lf)
            try:
                st = json.loads(self.path.read_text()) if self.path.exists() else {}
                for k in ("alerts", "acked", "logs", "revisions"):
                    st.setdefault(k, [] if k in ("alerts", "acked") else {})
                yield st
                if write:
                    tmp = Path(str(self.path) + ".tmp")
                    tmp.write_text(json.dumps(st, indent=1))
                    os.replace(tmp, self.path)
            finally:
                _flock.unlock(lf)

    # ---- test helpers
    def fire(self, alert: Alert) -> None:
        with self._state() as st:
            st["alerts"].append(alert.__dict__)

    def set_logs(self, service: str, environment: str, text: str) -> None:
        with self._state() as st:
            st["logs"][f"{service}:{environment}"] = text

    def set_revision(self, service: str, environment: str, revision: str, sha: str) -> None:
        with self._state() as st:
            st["revisions"][f"{service}:{environment}:{revision}"] = sha

    def acked(self) -> list[str]:
        with self._state(write=False) as st:
            return list(st["acked"])

    # ---- the port
    def pull_alerts(self, max_messages: int = 20) -> list[Alert]:
        with self._state(write=False) as st:
            pending = [a for a in st["alerts"] if a.get("ack_id") not in st["acked"]]
        return [Alert(**a) for a in pending[:max_messages]]

    def ack(self, alert: Alert) -> None:
        with self._state() as st:
            st["acked"].append(alert.ack_id)

    def logs(self, service: str, environment: str, start: str, end: str) -> str:
        with self._state(write=False) as st:
            return st["logs"].get(f"{service}:{environment}", "")

    def revision_sha(self, service: str, environment: str, revision: str | None) -> str | None:
        with self._state(write=False) as st:
            return st["revisions"].get(f"{service}:{environment}:{revision}")
