"""The `none` sandbox passes only the host variables it is configured to pass through."""

import asyncio

from factory.adapters.sandbox_none import NoneSandbox, minimal_env
from factory.ports.sandbox import SandboxSpec


def test_minimal_env_drops_unlisted_host_variables(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("FACTORY_GITEA_TOKEN", "secret")
    env = minimal_env("/home/x")
    assert "TEST_DATABASE_URL" not in env
    assert "FACTORY_GITEA_TOKEN" not in env


def test_minimal_env_passes_listed_variables_when_set(monkeypatch):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    monkeypatch.delenv("MISSING_VAR", raising=False)
    env = minimal_env("/home/x", ("TEST_DATABASE_URL", "MISSING_VAR"))
    assert env["TEST_DATABASE_URL"] == "postgresql://x"
    assert "MISSING_VAR" not in env


def test_exec_sees_configured_variable(monkeypatch, tmp_path):
    monkeypatch.setenv("TEST_DATABASE_URL", "postgresql://x")
    work = tmp_path / "run" / "work"
    work.mkdir(parents=True)
    box = NoneSandbox(("TEST_DATABASE_URL",))
    spec = SandboxSpec(run_id="t", work_dir=work, image="", network="off")
    result = asyncio.run(box.exec(spec, "printf %s \"$TEST_DATABASE_URL\""))
    assert result.output == "postgresql://x"
