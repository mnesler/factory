"""The `none` Sandbox adapter: tools run directly on the host inside the worktree.

Opt-in per run only; never the default and refused in forge mode.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import time

from factory.ports.sandbox import ExecResult, SandboxSpec

TIMEOUT_NOTE = ("\n[Command timed out after {ms} ms and was terminated. "
                "If it needs longer, re-run it with a larger timeout_ms (max 600000).]")
STOPPED_NOTE = "\n[The run was stopped; this command was terminated.]"

class RunProcesses:
    """Process groups of the commands running per run, so a stop can end them.

    A stop used to wait for the command to finish on its own (tsp-demo-mixed 22+1: over ten minutes inside the
    repository's test suite), and Verify then started its next command. Each sandbox keeps its own, and teardown
    forgets the run, so a stop never outlives the run it ended.
    """

    def __init__(self) -> None:
        self.running: dict[str, set[int]] = {}
        self.stopped: set[str] = set()

    def interrupt(self, run_id: str, grace_s: float = 2.0) -> None:
        """End the run's running commands (SIGTERM, then SIGKILL) and refuse any new one."""
        self.stopped.add(run_id)
        pids = set(self.running.get(run_id, ()))
        for pid in pids:
            _signal_group(pid, signal.SIGTERM)
        if pids:
            with contextlib.suppress(RuntimeError):  # no running loop: SIGTERM only
                asyncio.get_running_loop().call_later(grace_s, lambda: [_signal_group(p, signal.SIGKILL) for p in pids])

    def forget(self, run_id: str) -> None:
        self.stopped.discard(run_id)
        self.running.pop(run_id, None)


def stopped_result() -> ExecResult:
    return ExecResult(exit_code=130, output=STOPPED_NOTE.lstrip(), duration_ms=0)


def minimal_env(home: str, passthrough: tuple[str, ...] = ()) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": home,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "CI": "1",
    }
    for name in passthrough:
        if name in os.environ:
            env[name] = os.environ[name]
    return env


async def run_process(argv: list[str], cwd: str | None, env: dict[str, str], timeout_ms: int,
                      grace_s: float = 2.0, procs: RunProcesses | None = None,
                      run_id: str = "") -> ExecResult:
    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True,
    )
    if procs is not None:
        procs.running.setdefault(run_id, set()).add(proc.pid)
    try:
        result = await _collect(proc, start, timeout_ms, grace_s)
    finally:
        if procs is not None:
            procs.running.get(run_id, set()).discard(proc.pid)
    if procs is not None and run_id in procs.stopped and not result.timed_out:
        result.output += STOPPED_NOTE
    return result


async def _collect(proc: asyncio.subprocess.Process, start: float, timeout_ms: int, grace_s: float) -> ExecResult:
    chunks: list[bytes] = []

    async def pump() -> None:
        assert proc.stdout is not None
        while True:
            data = await proc.stdout.read(65536)
            if not data:
                break
            chunks.append(data)

    reader = asyncio.create_task(pump())
    timed_out = False
    try:
        await asyncio.wait_for(proc.wait(), timeout_ms / 1000)
    except TimeoutError:
        timed_out = True
        _signal_group(proc.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), grace_s)
        except TimeoutError:
            _signal_group(proc.pid, signal.SIGKILL)
            await proc.wait()
    try:
        await asyncio.wait_for(reader, 5)
    except TimeoutError:
        reader.cancel()
    output = b"".join(chunks).decode(errors="replace")
    if timed_out:
        output += TIMEOUT_NOTE.format(ms=timeout_ms)
    code = proc.returncode if proc.returncode is not None else -9
    return ExecResult(exit_code=124 if timed_out else code, output=output,
                      duration_ms=int((time.monotonic() - start) * 1000), timed_out=timed_out)


def _signal_group(pid: int, sig: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(os.getpgid(pid), sig)


class NoneSandbox:
    name = "none"

    def __init__(self, env_passthrough: tuple[str, ...] = ()) -> None:
        self.env_passthrough = env_passthrough
        self.procs = RunProcesses()

    def ensure(self, spec: SandboxSpec) -> None:
        spec.work_dir.mkdir(parents=True, exist_ok=True)
        (spec.work_dir.parent / "home").mkdir(exist_ok=True)

    async def exec(self, spec: SandboxSpec, command: str, timeout_ms: int = 120_000) -> ExecResult:
        if spec.run_id in self.procs.stopped:
            return stopped_result()
        self.ensure(spec)
        env = minimal_env(str(spec.work_dir.parent / "home"), self.env_passthrough)
        env["WORK"] = str(spec.work_dir)
        return await run_process(["/bin/sh", "-c", command], str(spec.work_dir), env, timeout_ms,
                                 procs=self.procs, run_id=spec.run_id)

    def interrupt(self, run_id: str) -> None:
        self.procs.interrupt(run_id)

    def teardown(self, run_id: str) -> None:
        self.procs.forget(run_id)
