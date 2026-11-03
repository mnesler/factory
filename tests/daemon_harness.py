"""Run real `factory serve` daemons as subprocesses (crash, restart and HTTP tests)."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from tests.conftest import default_storage_backend, free_port, storage_overrides


def write_config(home: Path, extra: str = "", port: int | None = None, script: str = "factory.testing:happy_path",
                 storage: str | None = None) -> int:
    port = port or free_port()
    home.mkdir(parents=True, exist_ok=True)
    st = storage_overrides(storage or default_storage_backend()).get("storage")
    storage_cfg = f'[storage]\nbackend = "postgres"\nurl = "{st["url"]}"\n' if st else ""
    (home / "config.toml").write_text(f"""{storage_cfg}
[daemon]
port = {port}

[sandbox]
backend = "none"

[models]
backend = "scripted"
script = "{script}"

[notify]
backend = "recording"
desktop = false

[judges]
enabled = false
{"" if "[postmortem]" in extra else "[postmortem]" + chr(10) + "enabled = false"}
{extra}
""")
    return port


class Daemon:
    def __init__(self, home: Path, port: int, env: dict[str, str] | None = None):
        self.home, self.port = home, port
        self.env = env or {}
        self.proc: subprocess.Popen[bytes] | None = None
        self.url = f"http://127.0.0.1:{port}"

    def start(self, wait: bool = True, extra_env: dict[str, str] | None = None) -> Daemon:
        env = {**os.environ, "FACTORY_HOME": str(self.home), "PYDANTIC_AI_NO_BANNER": "1", **self.env,
               **(extra_env or {})}
        log = open(self.home / "daemon-test.log", "ab")  # noqa: SIM115 - owned by the daemon process
        own_group = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32"
                     else {"start_new_session": True})
        self.proc = subprocess.Popen([sys.executable, "-m", "factory.cli", "serve"], env=env, stdout=log, stderr=log,
                                     **own_group)
        if wait:
            self.wait_healthy()
        return self

    def wait_healthy(self, timeout: float = 60) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc and self.proc.poll() is not None:
                raise RuntimeError(f"daemon exited with {self.proc.returncode}: {self.log_tail()}")
            try:
                if httpx.get(self.url + "/api/health", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.2)
        raise TimeoutError(f"daemon not healthy: {self.log_tail()}")

    def log_tail(self, n: int = 40) -> str:
        p = self.home / "daemon-test.log"
        return "\n".join(p.read_text(errors="replace").splitlines()[-n:]) if p.exists() else ""

    def kill9(self) -> None:
        assert self.proc
        if sys.platform == "win32":  # the venv's python.exe is a launcher; end it and the daemon it started
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True, check=False)
        else:
            os.kill(self.proc.pid, signal.SIGKILL)
        self.proc.wait()

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            # Windows has no SIGTERM; Ctrl+Break reaches the daemon's own process group and uvicorn shuts down on it.
            self.proc.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGTERM)
            try:
                self.proc.wait(15)
            except subprocess.TimeoutExpired:
                self.kill9()

    # ---- API
    def call(self, method: str, path: str, **kw: Any) -> Any:
        r = httpx.request(method, self.url + path, timeout=30, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path}: {r.status_code} {r.text}")
        return r.json()

    def run(self, run_id: str) -> dict[str, Any]:
        return self.call("GET", f"/api/runs/{quote(run_id, safe='')}")["run"]

    def wait_for(self, predicate: Callable[[], Any], timeout: float = 90, what: str = "") -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                value = predicate()
            except (httpx.HTTPError, RuntimeError):
                value = None
            if value:
                return value
            time.sleep(0.2)
        raise TimeoutError(f"timed out waiting for {what}; daemon log:\n{self.log_tail()}")

    def wait_status(self, run_id: str, statuses: tuple[str, ...] = ("succeeded", "failed", "stopped"),
                    timeout: float = 120) -> dict[str, Any]:
        return self.wait_for(lambda: (r := self.run(run_id)) and r["status"] in statuses and r, timeout,
                             f"{run_id} in {statuses}")

    def wait_pause(self, run_id: str, signal_: str | None = None, timeout: float = 90) -> dict[str, Any]:
        def check() -> Any:
            p = self.run(run_id).get("pause") or {}
            return p if p.get("kind") == "human" and (signal_ in (None, p.get("signal"))) else None

        return self.wait_for(check, timeout, f"pause {signal_}")

    def notifications(self) -> list[dict[str, Any]]:
        p = self.home / "notifications.jsonl"
        return [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []
