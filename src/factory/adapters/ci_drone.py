"""The `drone` CI adapter (Drone REST API)."""

from __future__ import annotations

import os
from typing import Any

from factory.adapters import http
from factory.ports.ci import Build, RepoSettings


class DroneCI:
    name = "drone"

    def __init__(self, url: str, token: str | None = None, sonar: Any = None):
        self.url = url.rstrip("/")
        self.sonar = sonar  # adapters.sonar.SonarQube: explains a failed quality gate
        token = token or os.environ.get("FACTORY_DRONE_TOKEN", "")
        self.http = http.client(base_url=f"{self.url}/api", timeout=30,
                                headers={"Authorization": f"Bearer {token}"} if token else {})

    def _get(self, path: str, **params: Any) -> Any:
        r = self.http.get(path, params=params or None)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()

    @staticmethod
    def _build(b: dict[str, Any]) -> Build:
        failed, errored = [], False
        for stage in b.get("stages") or []:
            if stage.get("error"):
                errored = True
            for step in stage.get("steps") or []:
                if step.get("status") == "failure":
                    failed.append(step["name"])
                    if not step.get("started"):
                        errored = True  # failed before it ran: image pull, runner
                elif step.get("status") in ("error", "killed"):
                    errored = True
        return Build(number=b["number"], status=b["status"], sha=b.get("after", ""), event=b.get("event", ""),
                     failed_steps=failed, errored_before_run=errored)

    def latest_build(self, repo: str, sha: str, event: str = "pull_request") -> Build | None:
        for page in range(1, 6):
            builds = self._get(f"/repos/{repo}/builds", page=page, per_page=50) or []
            for b in builds:
                if b.get("after") == sha and b.get("event") == event:
                    full = self._get(f"/repos/{repo}/builds/{b['number']}") or b
                    return self._build(full)
            if len(builds) < 50:
                break
        return None

    def get_build(self, repo: str, number: int) -> Build | None:
        b = self._get(f"/repos/{repo}/builds/{number}")
        return self._build(b) if b else None

    def failed_step_logs(self, repo: str, number: int) -> list[tuple[str, str]]:
        b = self._get(f"/repos/{repo}/builds/{number}") or {}
        out = []
        for stage in b.get("stages") or []:
            for step in stage.get("steps") or []:
                if step.get("status") == "failure":
                    lines = self._get(f"/repos/{repo}/builds/{number}/logs/{stage['number']}/{step['number']}") or []
                    log = "".join(line.get("out", "") for line in lines)
                    if self.sonar and "QUALITY GATE STATUS: FAILED" in log:
                        report = self.sonar.gate_report(repo.replace("/", "_"), b.get("after", ""), pull_request(b))
                        log = f"{report}\n\n{log}" if report else log  # first: long logs keep their head
                    out.append((step["name"], log))
        return out

    def restart(self, repo: str, number: int) -> int:
        r = self.http.post(f"/repos/{repo}/builds/{number}")
        r.raise_for_status()
        return int(r.json()["number"])

    def sign(self, repo: str, pipeline: str) -> str | None:
        r = self.http.post(f"/repos/{repo}/sign", json={"data": pipeline})
        r.raise_for_status()
        return str(r.json()["data"])

    def repo_settings(self, repo: str) -> RepoSettings:
        info = self._get(f"/repos/{repo}")
        if info is None:
            return RepoSettings(protected=False, pull_request_secrets=[], exists=False)
        secrets = self._get(f"/repos/{repo}/secrets") or []
        return RepoSettings(protected=bool(info.get("protected")),
                            pull_request_secrets=sorted(s["name"] for s in secrets if s.get("pull_request")))


def pull_request(build: dict[str, Any]) -> str | None:
    """The PR number of a pull_request build (Gitea refs are refs/pull/<n>/head)."""
    ref = build.get("ref", "")
    return ref.split("/")[2] if build.get("event") == "pull_request" and ref.startswith("refs/pull/") else None
