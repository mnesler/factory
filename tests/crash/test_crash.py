"""Crash, restart, singleton and upgrade tests against real daemons (spec Section 23.1)."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from factory.engine import runtime
from factory.testing import make_python_repo
from tests.daemon_harness import Daemon, write_config

pytestmark = pytest.mark.slow


def snap_tree(home: Path, run_id: str, sha: str) -> str:
    snap = home / "runs" / run_id.replace("/", "_") / "snap.git"
    return subprocess.run(["git", "--git-dir", str(snap), "rev-parse", f"{sha}^{{tree}}"], capture_output=True,
                          text=True, check=True).stdout.strip()


def start_run(d: Daemon, repo: Path, run_id: str, **kw) -> str:
    return d.call("POST", "/api/runs", json={"goal": "add two numbers", "repo": str(repo), "sandbox": "none",
                                             "run_id": run_id, **kw})["run_id"]


def test_kill9_during_mutating_tool_step_resumes_with_identical_tree(tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    # Uninterrupted reference run.
    ref_home = tmp_path / "ref"
    ref = Daemon(ref_home, write_config(ref_home), {"FACTORY_TEST_SHELL_SLEEP": "0.1"}).start()
    try:
        start_run(ref, repo, "same-run")
        ref_run = ref.wait_status("same-run")
        assert ref_run["status"] == "succeeded"
        ref_tree = snap_tree(ref_home, "same-run", ref_run["head_sha"])
    finally:
        ref.stop()

    home = tmp_path / "home"
    d = Daemon(home, write_config(home), {"FACTORY_TEST_SHELL_SLEEP": "6"}).start()
    marker = home / "runs" / "same-run" / "work" / "started.marker"
    try:
        start_run(d, repo, "same-run")
        d.wait_for(marker.exists, 90, "the shell step to start")
        d.kill9()
        d.env["FACTORY_TEST_SHELL_SLEEP"] = "0.1"
        d.start()
        run = d.wait_status("same-run", timeout=120)
        assert run["status"] == "succeeded"
        assert snap_tree(home, "same-run", run["head_sha"]) == ref_tree
        tools = d.call("GET", "/api/runs/same-run/events.json", params={"kinds": "tool_call"})
        shells = [t for t in tools if t["payload"]["tool"] == "shell"]
        assert len(shells) == 1  # the interrupted step re-executed once, from its recorded base_sha
        assert shells[0]["payload"]["base_sha"] == next(t for t in tools if t["node_id"] == "Implement")["payload"]["sha"]
    finally:
        d.stop()


def test_kill9_during_human_pause_then_resume(tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    home = tmp_path / "home"
    d = Daemon(home, write_config(home)).start()
    try:
        start_run(d, repo, "paused-run", approve_plan=True)
        pause = d.wait_pause("paused-run", "plan_approval")
        d.kill9()
        d.start()
        again = d.wait_pause("paused-run", "plan_approval")
        assert again["pause_id"] == pause["pause_id"]
        d.call("POST", "/api/runs/paused-run/resume", json={"action": "approve", "pause_id": pause["pause_id"]})
        assert d.wait_status("paused-run")["status"] == "succeeded"
        assert any(n["kind"] == "escalation" for n in d.notifications())
    finally:
        d.stop()


def test_second_daemon_is_refused_and_lock_survives_kill9(tmp_path):
    home = tmp_path / "home"
    port = write_config(home)
    first = Daemon(home, port).start()
    try:
        second = subprocess.run([sys.executable, "-m", "factory.cli", "serve"], capture_output=True, text=True,
                                env={**os.environ, "FACTORY_HOME": str(home)}, timeout=60)
        assert second.returncode == 1
        assert "another Factory daemon owns this store" in second.stderr
        assert str(first.call("GET", "/api/health")["pid"]) in second.stderr  # not the launcher's pid
        first.kill9()
        Daemon(home, port).start().stop()
    finally:
        first.stop()


# The bump patch moves the daemon to the next workflow version; runs started before it stay on the current one.
NEXT_VERSION = f"factory-wf-{runtime.WORKFLOW_COMPAT_N + 1}"

PATCH_NO_BUMP = """
import factory.domain.prompts as p
p.IMPLEMENT_PROMPT = p.IMPLEMENT_PROMPT + "\\n(changed wording, same step sequence)"
"""

PATCH_BUMP = """
from dbos import DBOS
import factory.engine.runtime as rt
import factory.engine.router as router
rt.WORKFLOW_COMPAT_N += 1
rt.APP_VERSION = f"factory-wf-{rt.WORKFLOW_COMPAT_N}"

@DBOS.step()
async def extra_audit_step(run_id: str, node_id: str) -> None:
    return None

_orig = router.node_started

async def node_started(run_id, node_id, node_type, state):
    await extra_audit_step(run_id, node_id)
    return await _orig(run_id, node_id, node_type, state)

router.node_started = node_started
"""


def _plugin(tmp_path: Path, name: str, body: str) -> dict[str, str]:
    d = tmp_path / name
    d.mkdir()
    (d / "sitecustomize.py").write_text(textwrap.dedent(body))
    return {"PYTHONPATH": f"{d}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"}


def test_upgrade_without_bump_recovers_and_with_bump_migrates(tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    home = tmp_path / "home"
    port = write_config(home)
    d = Daemon(home, port, {"FACTORY_TEST_SHELL_SLEEP": "6"}).start()
    try:
        start_run(d, repo, "upg-a")
        d.wait_for((home / "runs" / "upg-a" / "work" / "started.marker").exists, 90, "shell start")
        d.kill9()
        # A code change that keeps the step sequence and N: the run recovers under the new code.
        d.env = {"FACTORY_TEST_SHELL_SLEEP": "6", **_plugin(tmp_path, "nobump", PATCH_NO_BUMP)}
        d.start()
        assert d.wait_status("upg-a", timeout=120)["status"] == "succeeded"

        start_run(d, repo, "upg-b")
        d.wait_for((home / "runs" / "upg-b" / "work" / "started.marker").exists, 90, "shell start")
        d.kill9()
        # A step-sequence change with a bumped N: the old run is listed, not silently resumed or stranded.
        d.env = {"FACTORY_TEST_SHELL_SLEEP": "0.1", **_plugin(tmp_path, "bump", PATCH_BUMP)}
        d.start()
        pending = d.call("GET", "/api/upgrade-runs")
        assert [p["run_id"] for p in pending] == ["upg-b"] and pending[0]["app_version"] == runtime.APP_VERSION
        assert pending[0]["node"] == "Implement"
        migrated = d.call("POST", "/api/upgrade-runs")
        assert migrated[0]["new_workflow_id"] == f"upg-b@{NEXT_VERSION}"
        run = d.wait_status("upg-b", timeout=120)
        assert run["status"] == "succeeded" and run["app_version"] == NEXT_VERSION
        assert d.call("GET", "/api/upgrade-runs") == []
    finally:
        d.stop()


def test_kill9_between_drain_and_next_model_request_delivers_steer_once(tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    home = tmp_path / "home"
    out = tmp_path / "out"
    out.mkdir()
    d = Daemon(home, write_config(home, script="factory.testing:steer_crash",
                                  extra="[watchdog]\nstagnation_rounds = 1000\n"),
               {"FACTORY_TEST_OUT": str(out)}).start()
    try:
        start_run(d, repo, "steer-crash")
        d.wait_for(lambda: any(e["node_id"] == "Implement" for e in d.call(
            "GET", "/api/runs/steer-crash/events.json", params={"kinds": "tool_call"})), 90, "Implement tools")
        d.call("POST", "/api/runs/steer-crash/steer", json={"message": "CRASH-STEER: write calc.py now"})
        d.wait_for((out / "steer-seen").exists, 60, "the steered model request")
        d.kill9()
        d.start()
        try:
            run = d.wait_status("steer-crash", timeout=60)
        except TimeoutError:
            raise AssertionError((out / "requests.log").read_text()[:2500]) from None
        assert run["status"] == "succeeded", (run, d.log_tail())
        assert (out / "steer-count").read_text() == "1"
        handoffs = d.call("GET", "/api/runs/steer-crash/details")["handoffs"]
        assert [h["status"] for h in handoffs] == ["acted_on"]
    finally:
        d.stop()


FORGE_CFG = """
[forge]
backend = "fake"
repos = ["acme/api"]
reconcile_interval = "1s"

[ci]
backend = "fake"
"""


def test_kill9_during_await_ci_result_delivered_while_down(tmp_path):
    from factory.adapters.ci_fake import FakeCI
    from factory.adapters.forge_fake import FakeForge
    from tests.engine.forge_harness import ISSUE_BODY, PY_FILES, REPO

    home = tmp_path / "home"
    port = write_config(home, extra=FORGE_CFG, script="tests.crash.forge_script:script")
    forge = FakeForge(home / "fake-forge")
    forge.create_repo(REPO, PY_FILES)
    forge.protect_branch(REPO, "main", [], 0)
    ci = FakeCI(home / "fake-ci.json")
    ci.set_default("running")
    root = Path(__file__).resolve().parents[2]
    d = Daemon(home, port, {"PYTHONPATH": f"{root}{os.pathsep}{os.environ.get('PYTHONPATH', '')}"}).start()
    try:
        issue = forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = f"acme+api+{issue.number}+1"
        d.wait_for(lambda: (d.run(rid).get("pause") or {}).get("kind") == "ci", 120, "AwaitCI")
        d.kill9()
        ci.finish_all("success")  # the result arrives while the daemon is down; no webhook will tell us
        d.start()
        assert d.wait_status(rid, timeout=120)["status"] == "succeeded"
        assert forge.get_issue(REPO, issue.number).state == "closed"
    finally:
        d.stop()
