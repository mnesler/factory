"""A test command in verify.toml gets at least [gate] command_timeout, whatever its locked timeout_ms says."""

from __future__ import annotations

import pytest

from factory.testing import make_python_repo
from tests.engine.harness import Engine
from tests.engine.scripts import Script

pytestmark = pytest.mark.asyncio


async def test_test_commands_wait_at_least_the_configured_floor(tmp_home, tmp_path):
    seen: list[tuple[str, int]] = []
    async with Engine(tmp_home, Script(), config={"gate": {"command_timeout": "45m"}}) as e:
        sandbox = e.c.sandboxes["none"]
        real = sandbox.exec

        async def spy(spec, command, timeout_ms=120_000):
            seen.append((command, timeout_ms))
            return await real(spec, command, timeout_ms)

        sandbox.exec = spy
        rid = await e.start(repo=str(make_python_repo(tmp_path / "repo")))
        assert (await e.wait(rid))["status"] == "succeeded"
    pytest_runs = [t for c, t in seen if "pytest" in c]
    assert pytest_runs and all(t == 45 * 60 * 1000 for t in pytest_runs)  # verify.toml says 600000
