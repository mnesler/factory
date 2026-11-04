"""The `fake` CI adapter: builds keyed by SHA in a JSON file. By default every pipeline passes."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from factory.adapters import _flock
from factory.ports.ci import Build, RepoSettings


class FakeCI:
    name = "fake"

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def persistent(cls, path: Path) -> FakeCI:
        return cls(path)

    @contextmanager
    def _state(self, write: bool = True) -> Iterator[dict[str, Any]]:
        with open(str(self.path) + ".lock", "a+") as lf:
            _flock.lock_exclusive(lf)
            try:
                st = json.loads(self.path.read_text()) if self.path.exists() else {}
                st.setdefault("builds", {})
                st.setdefault("default", "success")
                st.setdefault("settings", {})
                st.setdefault("logs", {})
                st.setdefault("restarts", [])
                yield st
                if write:
                    tmp = Path(str(self.path) + ".tmp")
                    tmp.write_text(json.dumps(st, indent=1))
                    os.replace(tmp, self.path)
            finally:
                _flock.unlock(lf)

    # ---- test helpers
    def set_default(self, status: str) -> None:
        with self._state() as st:
            st["default"] = status

    def script(self, sha: str, statuses: list[str], failed_steps: list[str] | None = None,
               logs: dict[str, str] | None = None, errored_before_run: bool = False) -> None:
        """Successive builds for `sha` (a restart moves to the next status)."""
        with self._state() as st:
            st["builds"][sha] = {"queue": statuses, "failed_steps": failed_steps or [], "builds": [],
                                 "errored_before_run": errored_before_run}
            st["logs"][sha] = logs or {}

    def set_settings(self, repo: str, protected: bool, pull_request_secrets: list[str]) -> None:
        with self._state() as st:
            st["settings"][repo] = {"protected": protected, "pull_request_secrets": pull_request_secrets}

    def finish_all(self, status: str) -> None:
        """Complete every unfinished build with `status`, and make it the default for new builds."""
        with self._state() as st:
            st["default"] = status
            for b in st["builds"].values():
                for x in b["builds"]:
                    if x["status"] not in ("success", "failure", "error", "killed"):
                        x["status"] = status
                b["queue"] = [status if q not in ("success", "failure", "error", "killed") else q for q in b["queue"]]

    def restarts(self) -> list[Any]:
        with self._state(write=False) as st:
            return list(st["restarts"])

    # ---- the port
    def _ensure(self, st: dict[str, Any], repo: str, sha: str) -> dict[str, Any]:
        b = st["builds"].setdefault(sha, {"queue": [st["default"]], "failed_steps": [], "builds": [],
                                          "errored_before_run": False})
        if not b["builds"]:
            n = 100 + sum(len(x["builds"]) for x in st["builds"].values())
            b["builds"].append({"number": n, "status": b["queue"][0], "repo": repo})
        return b

    def latest_build(self, repo: str, sha: str, event: str = "pull_request") -> Build | None:
        with self._state() as st:
            b = self._ensure(st, repo, sha)
            last = b["builds"][-1]
            return Build(last["number"], last["status"], sha, event,
                         b["failed_steps"] if last["status"] == "failure" else [],
                         b["errored_before_run"] and last["status"] in ("error", "killed"))

    def get_build(self, repo: str, number: int) -> Build | None:
        with self._state(write=False) as st:
            for sha, b in st["builds"].items():
                for x in b["builds"]:
                    if x["number"] == number:
                        return Build(number, x["status"], sha, "pull_request",
                                     b["failed_steps"] if x["status"] == "failure" else [],
                                     b["errored_before_run"] and x["status"] in ("error", "killed"))
        return None

    def failed_step_logs(self, repo: str, number: int) -> list[tuple[str, str]]:
        with self._state(write=False) as st:
            for sha, b in st["builds"].items():
                if any(x["number"] == number for x in b["builds"]):
                    logs = st["logs"].get(sha, {})
                    return [(s, logs.get(s, f"{s} failed")) for s in b["failed_steps"]]
        return []

    def restart(self, repo: str, number: int) -> int:
        with self._state() as st:
            for b in st["builds"].values():
                if any(x["number"] == number for x in b["builds"]):
                    idx = len(b["builds"])
                    status = b["queue"][min(idx, len(b["queue"]) - 1)]
                    new = 100 + sum(len(x["builds"]) for x in st["builds"].values())
                    b["builds"].append({"number": new, "status": status, "repo": repo})
                    st["restarts"].append({"repo": repo, "from": number, "to": new})
                    return new
        raise KeyError(f"no build {number}")

    def sign(self, repo: str, pipeline: str) -> str | None:
        import hashlib

        return hashlib.sha256(f"{repo}\0{pipeline}".encode()).hexdigest()

    def repo_settings(self, repo: str) -> RepoSettings:
        with self._state(write=False) as st:
            s = st["settings"].get(repo, {"protected": True, "pull_request_secrets": ["sonar_token"]})
            return RepoSettings(s["protected"], s["pull_request_secrets"])
