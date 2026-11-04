"""Sandbox contract on every adapter; the container adapter is skipped without a working runtime."""

import asyncio
import os
import time

import pytest

from factory.adapters.sandbox_container import ContainerSandbox, detect_runtime
from factory.adapters.sandbox_none import NoneSandbox
from factory.ports.sandbox import SandboxSpec

RUNTIME = detect_runtime()


def sandboxes():
    yield pytest.param("none", id="none")
    yield pytest.param("container", id="container",
                       marks=[pytest.mark.container,
                              pytest.mark.skipif(RUNTIME is None, reason="no working container runtime")])


@pytest.fixture(params=list(sandboxes()))
def sb(request, tmp_path):
    work = tmp_path / "run" / "work"
    work.mkdir(parents=True)
    if request.param == "none":
        box = NoneSandbox()
        image = ""
    else:
        box = ContainerSandbox()
        image = os.environ.get("FACTORY_TEST_SANDBOX_IMAGE", "python:3.12-slim")
    spec = SandboxSpec(run_id=f"t-{tmp_path.name}", work_dir=work, image=image, network="off")
    box.ensure(spec)
    yield box, spec
    box.teardown(spec.run_id)


def run(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_exec_output_exit_code_and_cwd(sb):
    box, spec = sb
    res = run(box.exec(spec, "echo hello; echo err >&2; touch made.txt; exit 3"))
    assert res.exit_code == 3 and "hello" in res.output and "err" in res.output
    assert (spec.work_dir / "made.txt").exists()
    st = (spec.work_dir / "made.txt").stat()
    if hasattr(os, "getuid"):
        assert st.st_uid == os.getuid()


def test_env_not_inherited(sb, monkeypatch):
    box, spec = sb
    monkeypatch.setenv("FACTORY_SECRET_TOKEN", "s3cret")
    res = run(box.exec(spec, "env"))
    assert "s3cret" not in res.output and "OPENROUTER_API_KEY" not in res.output


def test_timeout_kills_process_group(sb):
    box, spec = sb
    start = time.monotonic()
    res = run(box.exec(spec, "(sleep 30; touch late.txt) & echo started; sleep 30", timeout_ms=1000))
    assert res.timed_out and "started" in res.output and "timed out" in res.output
    assert time.monotonic() - start < 15
    time.sleep(1)
    assert not (spec.work_dir / "late.txt").exists()


@pytest.mark.container
@pytest.mark.skipif(RUNTIME is None, reason="no working container runtime")
def test_container_isolation(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    secret = tmp_path / "host-secret.txt"
    secret.write_text("host")
    box = ContainerSandbox()
    spec = SandboxSpec(run_id=f"iso-{tmp_path.name}", work_dir=work,
                       image=os.environ.get("FACTORY_TEST_SANDBOX_IMAGE", "python:3.12-slim"), network="off")
    try:
        res = run(box.exec(spec, f"cat {secret} || echo unreadable; python -c \"import urllib.request as u; "
                                 "u.urlopen('http://example.com', timeout=5)\" || echo offline"))
        assert "unreadable" in res.output and "offline" in res.output
        box.teardown(spec.run_id)
        res2 = run(box.exec(spec, "echo recreated"))  # container gone -> recreated from the image
        assert "recreated" in res2.output
    finally:
        box.teardown(spec.run_id)
