"""The `docker` Observability adapter: container health-check failures and restart loops (spec Section 17.1).

Services are containers named `<app>-<env>` (the Docker deploy target); revisions map to Git SHAs through the
container's `git-sha` label.
"""

from __future__ import annotations

import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from factory.ports.observability import Alert

RESTART_LOOP = 3  # deaths of one container within a poll window


class DockerObservability:
    name = "docker"

    def __init__(self, state_path: Path, runtime: str = "docker"):
        self.state_path = state_path
        self.runtime = runtime

    def _state(self) -> dict[str, Any]:
        return json.loads(self.state_path.read_text()) if self.state_path.exists() else {"since": int(time.time())}

    def _save(self, st: dict[str, Any]) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(st))

    def _events(self, since: int, until: int) -> list[dict[str, Any]]:
        proc = subprocess.run([self.runtime, "events", "--since", str(since), "--until", str(until),
                               "--filter", "type=container", "--format", "{{json .}}"],
                              capture_output=True, text=True, timeout=60)
        return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]

    def pull_alerts(self, max_messages: int = 20) -> list[Alert]:
        st = self._state()
        since, until = st["since"], int(time.time())
        alerts: list[Alert] = []
        deaths: dict[str, int] = {}
        for ev in self._events(since, until):
            attrs = (ev.get("Actor") or {}).get("Attributes") or {}
            name = attrs.get("name", "")
            status = ev.get("status") or ev.get("Action") or ""
            if "-" not in name:
                continue
            service, env = name.rsplit("-", 1)
            when = datetime.fromtimestamp(ev.get("time", until), UTC).isoformat()
            if status.startswith("health_status: unhealthy"):
                alerts.append(Alert(id=f"docker-{name}-unhealthy-{ev.get('time')}", policy="container-health",
                                    service=service, environment=env, condition="unhealthy", started_at=when,
                                    summary=f"{name} failed its health check", revision=attrs.get("image"),
                                    ack_id=f"{name}:{ev.get('time')}"))
            elif status == "die":
                deaths[name] = deaths.get(name, 0) + 1
                if deaths[name] == RESTART_LOOP:
                    alerts.append(Alert(id=f"docker-{name}-restart-loop-{ev.get('time')}", policy="restart-loop",
                                        service=service, environment=env, condition="restart-loop",
                                        started_at=when, summary=f"{name} died {RESTART_LOOP} times",
                                        revision=attrs.get("image"), ack_id=f"{name}:loop:{ev.get('time')}"))
        st["pending"] = [a.__dict__ for a in alerts] + st.get("pending", [])
        st["since"] = until
        self._save(st)
        return [Alert(**a) for a in st["pending"][:max_messages]]

    def ack(self, alert: Alert) -> None:
        st = self._state()
        st["pending"] = [a for a in st.get("pending", []) if a.get("ack_id") != alert.ack_id]
        self._save(st)

    def logs(self, service: str, environment: str, start: str, end: str) -> str:
        proc = subprocess.run([self.runtime, "logs", "--since", start, "--until", end, f"{service}-{environment}"],
                              capture_output=True, text=True, timeout=60)
        return proc.stdout + proc.stderr

    def revision_sha(self, service: str, environment: str, revision: str | None) -> str | None:
        proc = subprocess.run([self.runtime, "inspect", "-f", '{{index .Config.Labels "git-sha"}}',
                               f"{service}-{environment}"], capture_output=True, text=True, timeout=30)
        sha = proc.stdout.strip()
        return sha or None
