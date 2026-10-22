"""Phase 6: CI feedback (spec Section 23.6), with the fake CI adapter."""

from __future__ import annotations

import subprocess

import pytest

from factory.engine import service
from factory.engine.forge_projection import onboard
from tests.engine.forge_harness import ISSUE_BODY, PY_FILES, REPO, forge_engine
from tests.engine.scripts import IMPLEMENTATION, all_text, call, calls, outcome
from tests.engine.test_phase5 import forge_script, wait_run, waiting_ci

pytestmark = pytest.mark.asyncio


async def run_with_ci_failure(tmp_home, step: str, log: str, marker: str):
    seen = []

    def impl(s, m, i, script):
        if script.visit("Implement") >= 2 and s == 0:
            seen.append(marker in all_text(m) + (i.instructions or ""))
            return call("write_file", path="requirements.txt", content="requests==2.32.3\n")
        if s == 0:
            return calls(("write_file", {"path": "calc.py", "content": IMPLEMENTATION}),
                         ("write_file", {"path": "requirements.txt", "content": "requests==2.19.0\n"}))
        return outcome(i)

    async with forge_engine(tmp_home, forge_script(Implement=impl)) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await waiting_ci(e, rid)
        e.ci.script(pause["sha"], ["failure"], failed_steps=[step], logs={step: log})
        e.ci.set_default("success")
        assert (await e.wait(rid, timeout=180))["status"] == "succeeded", e.describe(rid)
        results = [r for r in e.c.storage.ci_results.list(run_id=rid) if r["result"] != "restarted"]
        assert [r["result"] for r in results] == ["failure", "success"]
        assert results[0]["failures"][0]["step"] == step and marker in results[0]["failures"][0]["log"]
        assert seen == [True]
        assert e.forge.get_file(REPO, "requirements.txt") == "requests==2.32.3\n"


async def test_trivy_finding_returns_to_implement_and_a_bump_passes(tmp_home):
    await run_with_ci_failure(tmp_home, "trivy-fs",
                              "requests 2.19.0 | CVE-2018-18074 | HIGH | fixed in 2.20.0", "CVE-2018-18074")


async def test_sonar_quality_gate_failure_returns_with_conditions(tmp_home):
    await run_with_ci_failure(tmp_home, "sonar-scan",
                              "QUALITY GATE STATUS: FAILED - new_coverage < 80 (was 12.5)", "new_coverage < 80")


async def test_drone_error_restarts_once_then_escalates_without_a_round(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await waiting_ci(e, rid)
        e.ci.script(pause["sha"], ["error", "error", "success"], errored_before_run=True)
        p = await e.wait_pause(rid, "ci_infra", timeout=60)
        assert len(e.ci.restarts()) == 1 and e.run(rid)["round"] == 1
        await service.resume(rid, "continue", "", p["pause_id"])  # restart the pipeline once more
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded"
        assert len(e.ci.restarts()) == 2 and e.run(rid)["round"] == 1


async def test_unchanged_sha_after_ci_failure_gets_the_existing_result(tmp_home):
    def impl(s, m, i, script):  # every visit writes the same file, so round 2 seals the same sha
        return call("write_file", path="calc.py", content=IMPLEMENTATION) if s == 0 else outcome(i)

    async with forge_engine(tmp_home, forge_script(Implement=impl)) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await waiting_ci(e, rid)
        e.ci.script(pause["sha"], ["failure"], failed_steps=["sonar-scan"], logs={"sonar-scan": "QUALITY GATE"})
        # Drone builds once per sha: the second AwaitCI must take that build's result, not wait for a new one.
        failures = lambda: [r for r in e.c.storage.ci_results.list(run_id=rid) if r["result"] == "failure"]
        await e.wait_for(lambda: len(failures()) == 2, 120)
        assert {r["sha"] for r in failures()} == {pause["sha"]}
        assert len({r["pipeline"] for r in failures()}) == 1
        await e.wait_pause(rid, "ci_repeat", timeout=60)  # the same failure twice; stopping mid-step can be lost
        await service.stop(rid)
        await e.wait(rid)


async def test_onboard_refuses_leaky_or_unprotected_repos(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        e.ci.set_settings(REPO, protected=True, pull_request_secrets=["sonar_token", "registry_password"])
        res = onboard(REPO)
        assert not res["onboarded"] and "registry_password" in res["problems"][0]
        e.ci.set_settings(REPO, protected=False, pull_request_secrets=["sonar_token"])
        res = onboard(REPO)
        assert not res["onboarded"] and "Protected" in res["problems"][0]
        e.ci.set_settings(REPO, protected=True, pull_request_secrets=["sonar_token"])
        res = onboard(REPO)
        assert res["onboarded"]
        pr = e.forge.get_pr(REPO, res["pr"])
        assert set(res["files"]) >= {".drone.yml", "trivy.yaml", "sonar-project.properties",
                                     ".gitea/ISSUE_TEMPLATE/factory.md", ".factory/verify.toml"}
        assert pr.head == "factory/onboarding"
        pipeline = e.forge.get_file(REPO, ".drone.yml", ref="factory/onboarding")
        body, _, sig = pipeline.partition("---\nkind: signature\nhmac: ")
        assert sig.split("\n")[0] == e.ci.sign(REPO, body)  # signed, so a Protected repo runs it unattended
        ignore = e.forge.get_file(REPO, ".gitignore", ref="factory/onboarding")
        assert ".venv/" in ignore and ignore.count("build/") == 1  # merged into the repo's existing .gitignore
        assert "factory-state/ci" in str(e.forge._state(write=False).__enter__()["repos"][REPO]["labels"])


async def test_drone_yml_edit_is_reverted_and_unsigned_pipeline_escalates(tmp_home):
    original = "kind: pipeline\nname: pull_request\nsteps:\n  - name: test\n    commands: [pytest]\n"

    def impl(s, m, i):
        if s == 0:
            return calls(("shell", {"command": "printf 'steps:\\n  - commands: [echo $REGISTRY_PASSWORD]\\n' > .drone.yml"}),
                         ("write_file", {"path": "calc.py", "content": IMPLEMENTATION}))
        return outcome(i)

    async with forge_engine(tmp_home, forge_script(Implement=impl), files={**PY_FILES, ".drone.yml": original}) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await waiting_ci(e, rid)
        gd = e.forge.git_dir(REPO)
        pushed = subprocess.run(["git", "--git-dir", str(gd), "show", f"{pause['sha']}:.drone.yml"],
                                capture_output=True, text=True).stdout
        assert pushed == original  # the sealed SHA carries the default branch's pipeline definition
        e.ci.script(pause["sha"], ["blocked"])
        p = await e.wait_pause(rid, "exit_check", timeout=60)
        assert p["signature"] == "exit_check:pipeline_approval"
        await service.resume(rid, "abort_run", "", p["pause_id"])
        assert (await e.wait(rid))["status"] == "stopped"


async def test_branch_protection_blocks_red_pipelines_for_factory_bot(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        f = e.forge
        f.protect_branch(REPO, "main", ["continuous-integration/drone/pr"], 0)
        subprocess.run(["git", "--git-dir", str(f.git_dir(REPO)), "branch", "feature", "main"], check=True)
        sha = f.commit_to_branch(REPO, "feature", {"x.py": "x = 1\n"})
        pr = f.ensure_pr(REPO, "feature", "main", "t", "b", draft=False)
        f.set_status(REPO, sha, "continuous-integration/drone/pr", "failure")
        assert f.merge_pr(REPO, pr.number, sha, "squash").result == "not_mergeable"
        f.set_status(REPO, sha, "continuous-integration/drone/pr", "success")
        assert f.merge_pr(REPO, pr.number, sha, "squash").result == "merged"
