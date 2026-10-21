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
                      grace_s: float = 2.0) -> ExecResult:
    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True,
    )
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

    def ensure(self, spec: SandboxSpec) -> None:
        spec.work_dir.mkdir(parents=True, exist_ok=True)
        (spec.work_dir.parent / "home").mkdir(exist_ok=True)

    async def exec(self, spec: SandboxSpec, command: str, timeout_ms: int = 120_000) -> ExecResult:
        self.ensure(spec)
        env = minimal_env(str(spec.work_dir.parent / "home"), self.env_passthrough)
        env["WORK"] = str(spec.work_dir)
        return await run_process(["/bin/sh", "-c", command], str(spec.work_dir), env, timeout_ms)

    def teardown(self, run_id: str) -> None:
        pass
