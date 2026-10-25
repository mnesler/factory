"""The Sandbox port (spec Section 6.4)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

DEFAULT_TIMEOUT_MS = 120_000
MAX_TIMEOUT_MS = 600_000


@dataclass(frozen=True)
class SandboxSpec:
    run_id: str
    work_dir: Path
    image: str
    network: str | list[str]  # "off", "on", or allowed hosts
    publish: tuple[int, ...] = ()  # container ports the host must reach, on 127.0.0.1 (a coding agent's server)


@dataclass
class ExecResult:
    exit_code: int
    output: str
    duration_ms: int
    timed_out: bool = False


class Sandbox(Protocol):
    name: str

    def ensure(self, spec: SandboxSpec) -> None:
        """Create the run's environment, or recreate it if it is gone."""

    async def exec(self, spec: SandboxSpec, command: str, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> ExecResult: ...

    def interrupt(self, run_id: str) -> None:
        """End the run's running commands and refuse new ones: the run is stopping."""

    def teardown(self, run_id: str) -> None: ...
