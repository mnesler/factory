"""Phase 5: forge intake and delivery (spec Section 23.5)."""

from __future__ import annotations

import asyncio

import pytest

from factory.engine import reconciler, service
from factory.engine.forge_service import run_id_for
from tests.engine.forge_harness import ISSUE_BODY, REPO, forge_engine
from tests.engine.scripts import IMPLEMENTATION, Script, all_text, call, calls, finish, outcome, user_text

pytestmark = pytest.mark.asyncio


def forge_script(**handlers):
    plan = lambda st, m, i: finish(i, tasks=["implement add"], build="pytest",
                                   criteria=[{"id": "AC1", "text": "add returns the sum of two integers",
                                              "source": "human"}])
    return Script(**{"Plan": plan, **handlers})


async def wait_run(e, number=1, attempt=1, timeout=60):
    rid = run_id_for(REPO, number, attempt)
    await e.wait_for(lambda: e.c.storage.runs.get(rid), timeout)
    return rid


async def test_issue_to_merged_pr(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        issue = e.forge.add_issue(REPO, "Add an add function", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert rid == "acme+api+1+1"
        res = await e.wait(rid, timeout=120)
        assert res["status"] == "succeeded", e.describe(rid)
        assert e.node_sequence(rid)[-4:] == ["Seal", "PublishPR", "AwaitCI", "Merge"]
        fr = e.c.storage.forge_runs.get(rid)
        pr = e.forge.get_pr(REPO, fr["pr_number"])
        assert pr.merged and not pr.draft and f"Closes #{issue.number}" in pr.body
        assert e.forge.get_issue(REPO, issue.number).state == "closed"
        labels = e.forge.labels_of(REPO, issue.number)
        assert "factory-state/merged" in labels and "factory/ready" not in labels
        assert e.forge.get_file(REPO, "calc.py") == IMPLEMENTATION
        assert e.forge.get_file(REPO, ".factory/acceptance/1.toml") is not None
        plan = [cm for cm in e.forge.comments_of(REPO, issue.number) if f"factory:{rid}:plan" in cm["body"]]
        assert len(plan) == 1 and "AC1" in plan[0]["body"]


async def test_section_3_6_effects_are_idempotent(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        f = e.forge
        issue = f.add_issue(REPO, "x", ISSUE_BODY)
        for _ in range(2):  # a step re-executed after a crash repeats its external call
            f.set_labels(REPO, issue.number, ["factory-state/planning"], ["factory/ready"])
            f.upsert_comment(REPO, issue.number, "run:plan", "the plan")
            pr = f.ensure_pr(REPO, "main", "main", "t", "b", draft=False)
        assert len(f.effects("set_labels")) == 1 and len(f.effects("comment")) == 1
        assert len(f.effects("create_pr")) == 1
        f.commit_to_branch(REPO, "main", {"x.txt": "1"})
        import subprocess

        subprocess.run(["git", "--git-dir", str(f.git_dir(REPO)), "branch", "feature", "main"], check=True)
        f.commit_to_branch(REPO, "feature", {"y.txt": "1"})
        pr = f.ensure_pr(REPO, "feature", "main", "feat", "Closes #1", draft=False)
        assert f.merge_pr(REPO, pr.number, pr.head_sha, "squash").result == "merged"
        assert f.merge_pr(REPO, pr.number, pr.head_sha, "squash").result == "already_merged"
        assert len(f.effects("merge")) == 1


async def test_ready_twice_and_racing_passes_start_one_run(tmp_home):
    async with forge_engine(tmp_home, forge_script(), {"forge": {"backend": "fake", "repos": [REPO],
                                                                  "reconcile_interval": "1h"}}) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready", "factory/approve-plan"])
        await asyncio.gather(reconciler.trigger(REPO, "a"), reconciler.trigger(REPO, "b"),
                                   service.start_run({"issue": f"{REPO}#{issue.number}"}))
        rid = await wait_run(e, issue.number)
        await e.wait_pause(rid, "plan_approval")  # factory/approve-plan coexisted with factory/ready
        e.forge.human_label(REPO, issue.number, ["factory/ready"], [])  # labelled again while active
        await reconciler.trigger(REPO, "c")
        await asyncio.sleep(0.5)
        runs = [r["id"] for r in e.c.storage.runs.list()]
        assert runs == [rid]
        assert "factory/ready" not in e.forge.labels_of(REPO, issue.number)
        await service.stop(rid)
        await e.wait(rid)


async def test_reconciler_alone_starts_a_labelled_issue(tmp_home):
    async with forge_engine(tmp_home, forge_script(), {"forge": {"backend": "fake", "repos": [REPO],
                                                                  "reconcile_interval": "2s"}}) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number, timeout=15)  # no webhook, no trigger: the scheduled pass
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded"


async def test_issue_without_criteria_is_labelled_needs_spec(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        issue = e.forge.add_issue(REPO, "Vague", "## Goal\nmake it better\n", ["factory/ready"])
        await e.wait_for(lambda: "needs-spec" in e.forge.labels_of(REPO, issue.number), 15)
        assert "factory/ready" not in e.forge.labels_of(REPO, issue.number)
        assert e.c.storage.runs.list() == []
        assert any("Acceptance criteria" in cm["body"] for cm in e.forge.comments_of(REPO, issue.number))


async def test_a_plan_that_rewords_a_human_criterion_keeps_the_issue_text(tmp_home):
    """tsp-demo-mixed 21+1: Plan's copies were rejected twice ("AC1: " prefix, then none at all) and the run paused.
    The issue's criteria are now kept as written."""
    bad = forge_script(Plan=lambda s, m, i: finish(i, tasks=["t"], build="b", criteria=[
        {"id": "AC1", "text": "AC1: add works", "source": "human"}]))
    async with forge_engine(tmp_home, bad) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded", e.describe(rid)
        [restored] = e.events(rid, "plan_criteria_restored")
        assert "reworded" in restored["payload"]["differences"][0]
        [plan] = [ev for ev in e.events(rid, "node_outcome") if ev["node_id"] == "Plan"]
        assert plan["payload"]["outcome"]["context_updates"]["plan.criteria"] == [
            {"id": "AC1", "text": "add returns the sum of two integers", "source": "human"}]


async def test_reviewer_requests_changes_for_unmapped_criterion(tmp_home):
    from dbos import DBOS, SetWorkflowID

    from factory.engine.judges import review_workflow

    async with forge_engine(tmp_home, forge_script()):
        with SetWorkflowID("review-direct"):
            h = await DBOS.start_workflow_async(review_workflow, "r", "Review", 1, {
                "prompt": "diff", "sha": "abc", "unmapped_criteria": ["D1"]})
        verdict = (await h.get_result())["verdict"]
        assert verdict["decision"] == "request_changes"
        assert verdict["findings"][-1]["severity"] == "blocking" and "D1" in verdict["findings"][-1]["message"]


async def test_review_has_fresh_context_and_repeated_findings_trip(tmp_home):
    prompts = []

    def review(m, i):
        prompts.append("\n".join(str(getattr(p, "content", "")) for msg in m for p in msg.parts))
        return finish(i, decision="request_changes", rationale="no", findings=[
            {"severity": "blocking", "message": "FINDING-ONE: add lacks a docstring", "path": "calc.py", "line": 1}])

    def impl(step, m, i, script):  # each round changes the code, so Review sees two different SHAs
        if step == 0:
            return call("write_file", path="calc.py", content=f"{IMPLEMENTATION}# round {script.visit('Implement')}\n")
        return outcome(i)

    script = forge_script(Implement=impl)
    script.review = review
    async with forge_engine(tmp_home, script, {"rounds": {"default": 5}}) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        await e.wait_pause(rid, "review_repeat")
        assert len(prompts) == 2 and "FINDING-ONE" not in prompts[1]  # no earlier review rounds
        assert [r["decision"] for r in e.c.storage.reviews.list(run_id=rid)] == ["request_changes"] * 2
        assert e.node_sequence(rid).count("Implement") == 2  # request_changes with a passing Verify -> Implement
        await service.stop(rid)
        await e.wait(rid)


async def test_implement_sent_back_by_review_sees_the_findings(tmp_home):
    """With a plan the size of a real one, the findings used to be trimmed out of Implement's context."""
    seen = []

    def review(m, i):
        if not seen:
            return finish(i, decision="request_changes", rationale="no", findings=[
                {"severity": "blocking", "message": "FINDING-ONE: add lacks a docstring", "path": "calc.py",
                 "line": 1}])
        return finish(i, decision="approve", findings=[], rationale="ok")

    def impl(step, m, i, script):
        if step == 0 and script.visit("Implement") == 2:
            seen.append(all_text(m) + (i.instructions or ""))
            return call("write_file", path="calc.py", content=f'"""Adds."""\n{IMPLEMENTATION}')
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    big_plan = lambda st, m, i: finish(i, tasks=[f"Task {n}: implement add, then run the checks" * 4
                                                 for n in range(20)],
                                       build="Run the checks from the root. " * 300,
                                       criteria=[{"id": "AC1", "text": "add returns the sum of two integers",
                                                  "source": "human"}])
    script = forge_script(Plan=big_plan, Implement=impl)
    script.review = review
    async with forge_engine(tmp_home, script) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded", e.describe(rid)
        assert "FINDING-ONE: add lacks a docstring" in seen[0] and "calc.py" in seen[0]


async def test_the_reviewer_sees_the_locked_tests_it_is_asked_to_judge(tmp_home):
    """The prompt asks whether the locked tests really test the behavior, but the diff leaves locked files out and
    the reviewer has no tools: it only saw the mapping."""
    prompts = []

    def review(m, i):
        prompts.append("\n".join(str(getattr(p, "content", "")) for msg in m for p in msg.parts))
        return finish(i, decision="approve", findings=[], rationale="ok")

    script = forge_script()
    script.review = review
    async with forge_engine(tmp_home, script) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded", e.describe(rid)
        assert "# Locked acceptance tests" in prompts[0] and "assert add(-1, 1) == 0" in prompts[0]
        assert "never a blocking finding" in prompts[0]


async def test_a_lockfile_does_not_crowd_the_source_out_of_the_review_diff(tmp_home):
    """tsp-demo-mixed 22+2: package-lock.json filled the diff budget, and Review never saw frontend/src."""
    prompts = []

    def review(m, i):
        prompts.append("\n".join(str(getattr(p, "content", "")) for msg in m for p in msg.parts))
        return finish(i, decision="approve", findings=[], rationale="ok")

    lock = "{\n" + "".join(f'  "pkg-{n}": "1.0.{n}",\n' for n in range(20_000)) + "}\n"

    def impl(st, m, i):
        if st == 0:
            return calls(("write_file", {"path": "frontend/package-lock.json", "content": lock}),
                         ("write_file", {"path": "calc.py", "content": IMPLEMENTATION}))
        return outcome(i)

    script = forge_script(Implement=impl)
    script.review = review
    async with forge_engine(tmp_home, script) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded", e.describe(rid)
        assert "+def add(a, b):" in prompts[0] and "[diff truncated]" not in prompts[0]
        assert "pkg-1" not in prompts[0] and "- frontend/package-lock.json" in prompts[0]


async def test_review_cut_off_at_the_output_limit_is_retried_then_pauses(tmp_home):
    """tsp-demo-mixed 4+1: every review response ran to the output limit and the run failed after a green Verify."""
    from pydantic_ai.messages import ModelResponse, TextPart

    prompts = []

    def review(m, i):
        prompts.append("\n".join(str(getattr(p, "content", "")) for msg in m for p in msg.parts))
        if len(prompts) <= 6:  # two review attempts of three cut-off responses each
            return ModelResponse(parts=[TextPart("again " * 50)], finish_reason="length")
        return finish(i, decision="approve", findings=[], rationale="ok")

    script = forge_script()
    script.review = review
    async with forge_engine(tmp_home, script) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await e.wait_pause(rid, "model_output")
        assert pause["node_id"] == "Review" and "cut off at the output limit" in pause["summary"]
        assert "Return `approve`, or `request_changes`" in prompts[0]  # the node's instructions reach the reviewer
        assert "Keep the verdict short" not in prompts[0] and "Keep the verdict short" in prompts[3]
        assert len(e.events(rid, "model_output_retry")) == 1
        await service.resume(rid, "continue", "", pause["pause_id"])
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded", e.describe(rid)
        assert len(prompts) == 7


async def test_locked_test_edit_never_reaches_the_pr_branch(tmp_home):
    def impl(step, m, i):
        if step == 0:
            return calls(("shell", {"command": "printf 'def test_add():\\n    assert True\\n' > tests/test_calc.py"}),
                         ("write_file", {"path": "calc.py", "content": IMPLEMENTATION}))
        return outcome(i)

    async with forge_engine(tmp_home, forge_script(Implement=impl)) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded", e.describe(rid)
        seal = e.events(rid, "seal")
        assert seal[0]["payload"]["changed"] is True  # the overlay undid the edit; back through Verify
        pushes = e.forge.effects("push")
        import subprocess

        gd = e.forge.git_dir(REPO)
        for p in pushes:
            blob = subprocess.run(["git", "--git-dir", str(gd), "show", f"{p['sha']}:tests/test_calc.py"],
                                  capture_output=True, text=True).stdout
            assert "assert True" not in blob
        assert "assert add(2, 3) == 5" in e.forge.get_file(REPO, "tests/test_calc.py")


async def test_escalation_through_gitea_and_comment_commands(tmp_home):
    def impl(step, m, i, script):
        if step == 0:
            return call("write_file", path="calc.py", content=f"def add(a, b):\n    return -{script.visit('Implement')}\n")
        return outcome(i)

    async with forge_engine(tmp_home, forge_script(Implement=impl), {"rounds": {"simple": 1}}) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready", "complexity:simple"])
        rid = await wait_run(e, issue.number)
        pause = await e.wait_pause(rid, "round_cap")
        await e.wait_for(lambda: "needs-human-review" in e.forge.labels_of(REPO, issue.number), 10)
        fr = e.c.storage.forge_runs.get(rid)
        pr = e.forge.get_pr(REPO, fr["pr_number"])
        assert pr.draft
        assert any(f"factory:{rid}:transcript" in cm["body"] for cm in e.forge.comments_of(REPO, pr.number))
        esc = [cm for cm in e.forge.comments_of(REPO, issue.number) if f"factory:{rid}:escalation" in cm["body"]]
        assert esc and "/factory resume continue" in esc[0]["body"]
        e.forge.set_permission(REPO, "mallory", "read")
        e.forge.comment_as(REPO, issue.number, "mallory", "/factory resume abort_run")
        await reconciler.trigger(REPO, "r1")
        await asyncio.sleep(1)
        assert e.run(rid)["pause"]["pause_id"] == pause["pause_id"]  # a read-only user is ignored
        e.forge.set_permission(REPO, "bob", "write")
        cid = e.forge.comment_as(REPO, issue.number, "bob", "/factory resume continue")
        await reconciler.trigger(REPO, "r2")
        p2 = await e.wait_pause(rid, "round_cap", not_id=pause["pause_id"])
        assert "+1" in e.forge.comment(REPO, cid)["reactions"]
        e.forge.comment_as(REPO, issue.number, "bob", "/factory stop")
        await reconciler.trigger(REPO, "r3")
        assert (await e.wait(rid))["status"] == "stopped"
        assert p2


async def test_human_push_to_run_branch_escalates_external_push(tmp_home):
    import subprocess

    def impl(step, m, i):
        if step == 0:
            from factory.engine.forge_service import slug

            gd = e_ref["e"].forge.git_dir(REPO)
            subprocess.run(["git", "--git-dir", str(gd), "branch", "-f", f"factory/1-{slug('Add')}", "main"], check=True)
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    e_ref = {}
    async with forge_engine(tmp_home, forge_script(Implement=impl)) as e:
        e_ref["e"] = e
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await e.wait_pause(rid, "external_push", timeout=90)
        assert pause["actions"] == ["continue", "restart_node", "abort_run"]
        await service.resume(rid, "restart_node", "", pause["pause_id"])  # overwrite the remote with Factory's SHA
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded"


async def test_manual_state_label_edits_are_restored(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready", "factory/approve-plan"])
        rid = await wait_run(e, issue.number)
        pause = await e.wait_pause(rid, "plan_approval")
        e.forge.human_label(REPO, issue.number, ["factory-state/merged"], ["factory-state/authoring"])
        await service.resume(rid, "approve", "", pause["pause_id"])
        await e.wait_for(lambda: "factory-state/merged" not in e.forge.labels_of(REPO, issue.number)
                         or e.run(rid)["status"] == "succeeded", 30)
        await e.wait(rid, timeout=120)
        assert e.forge.labels_of(REPO, issue.number).count("factory-state/merged") == 1


async def test_failed_run_is_not_restarted_until_relabelled(tmp_home):
    async with forge_engine(tmp_home, forge_script(Implement=lambda s, m, i: outcome(i, status="FAIL",
                                                                                     failure_reason="no"))) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        assert (await e.confirm_failure(rid))["status"] == "failed"
        await reconciler.trigger(REPO, "again")
        await asyncio.sleep(1)
        assert len(e.c.storage.runs.list()) == 1
        e.forge.human_label(REPO, issue.number, ["factory/ready"], [])
        rid2 = await wait_run(e, issue.number, attempt=2)
        assert rid2 == "acme+api+1+2"
        await e.confirm_failure(rid2)


async def test_run_ids_do_not_collide():
    assert run_id_for("a-b/c", 1, 1) != run_id_for("a/b-c", 1, 1)


async def waiting_ci(e, rid, timeout=90):
    return await e.wait_for(lambda: (p := (e.run(rid) or {}).get("pause") or {}).get("kind") == "ci" and p, timeout)


async def test_merge_refuses_when_pr_head_differs_from_sealed_sha(tmp_home):
    async with forge_engine(tmp_home, forge_script()) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        await waiting_ci(e, rid)
        fr = e.c.storage.forge_runs.get(rid)
        e.forge.commit_to_branch(REPO, fr["branch"], {"extra.txt": "sneaky"})  # the PR head moves
        e.ci.finish_all("success")
        pause = await e.wait_pause(rid, "exit_check", timeout=60)
        assert "same_sha" in pause["signature"]
        assert not e.forge.get_pr(REPO, fr["pr_number"]).merged
        await service.resume(rid, "abort_run", "", pause["pause_id"])
        await e.wait(rid)


async def test_base_change_to_locked_regression_test_is_taken_into_the_lock(tmp_home):
    from factory.testing import verify_toml

    files = {".gitignore": "build/\n__pycache__/\n", ".factory/verify.toml": verify_toml(),
             "mathx.py": "def double(x):\n    return 2 * x\n",
             "tests/test_existing.py": "from mathx import double\n\ndef test_double():\n    assert double(2) == 4\n"}
    async with forge_engine(tmp_home, forge_script(), files=files) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        await waiting_ci(e, rid)
        upstream = ("from mathx import double\n\ndef test_double():\n    assert double(2) == 4\n\n"
                    "def test_double_zero():\n    assert double(0) == 0\n")
        e.forge.commit_to_branch(REPO, "main", {"tests/test_existing.py": upstream}, "upstream test change")
        e.ci.finish_all("success")
        assert (await e.wait(rid, timeout=180))["status"] == "succeeded", e.describe(rid)
        merges = [ev["payload"]["outcome"]["context_updates"].get("merge.result") for ev in e.events(rid, "node_outcome")
                  if ev["node_id"] == "Merge"]
        assert merges == ["updated", "merged"]
        assert not [w for w in e.c.storage.watchdog.list(rid) if w["signal"] == "gate_tamper"]
        assert [s["payload"]["changed"] for s in e.events(rid, "seal")] == [False, False]
        assert e.forge.get_file(REPO, "tests/test_existing.py") == upstream


async def test_duplicate_and_stale_ci_results(tmp_home):
    from dbos import DBOS

    from factory.engine import inbox

    async with forge_engine(tmp_home, forge_script()) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await waiting_ci(e, rid)
        sha = pause["sha"]
        e.ci.script(sha, ["error", "running"])
        await e.wait_for(lambda: e.ci.restarts(), 30)
        first = e.ci.restarts()[0]["from"]
        p2 = await waiting_ci(e, rid)
        assert str(p2["build"]) == str(e.ci.restarts()[0]["to"])
        # The earlier build's error, re-delivered by a webhook, must not be consumed by the new wait.
        stale = inbox.message("ci_result", "error", sha=sha, build=str(first))
        await DBOS.send_async(p2["workflow_id"], stale, "inbox", idempotency_key="webhook-redelivery")
        await e.wait_for(lambda: e.events(rid, "inbox_discarded"), 15)
        e.ci.finish_all("success")
        assert (await e.wait(rid, timeout=120))["status"] == "succeeded"
        results = [r["result"] for r in e.c.storage.ci_results.list(run_id=rid) if r["result"] != "restarted"]
        assert results == ["error", "success"]
        assert len(e.ci.restarts()) == 1


async def test_concurrent_runs_and_ci_waits_hold_no_code_slot(tmp_home):
    body2 = ISSUE_BODY.replace("Add an `add` function.", "Add another function.")
    async with forge_engine(tmp_home, forge_script(), {"daemon": {"concurrency": 1}}) as e:
        e.ci.set_default("running")
        i1 = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        r1 = await wait_run(e, i1.number)
        await waiting_ci(e, r1)
        i2 = e.forge.add_issue(REPO, "Add again", body2, ["factory/ready"])
        r2 = await wait_run(e, i2.number)
        await waiting_ci(e, r2)  # coded to completion while run 1 waits in AwaitCI with concurrency 1
        locks = [ev["payload"] for rid in (r1, r2) for ev in e.events(rid, "lock")]
        assert {f".factory/acceptance/{i1.number}.toml", f".factory/acceptance/{i2.number}.toml"} == {
            next(p for p in lk["acceptance"] if p.startswith(".factory/acceptance/")) for lk in locks}
        await service.stop(r1)
        await service.stop(r2)
        await e.wait(r1)
        await e.wait(r2)


async def test_conflicting_base_change_returns_to_implement(tmp_home):
    seen = []

    def impl(step, m, i, script):
        if script.visit("Implement") >= 2 and step == 0:
            seen.append("calc.py" in user_text(m) and "conflict" in user_text(m).lower())
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with forge_engine(tmp_home, forge_script(Implement=impl)) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        await waiting_ci(e, rid)
        e.forge.commit_to_branch(REPO, "main", {"calc.py": "def add(a, b):\n    return b + a  # upstream\n"})
        e.ci.finish_all("success")
        assert (await e.wait(rid, timeout=180))["status"] == "succeeded", e.describe(rid)
        merge = next(ev["payload"]["outcome"]["context_updates"] for ev in e.events(rid, "node_outcome")
                 if ev["node_id"] == "Merge")
        assert merge["merge.result"] == "conflict" and merge["merge.conflicts"] == ["calc.py"]
        assert seen == [True]


async def test_ci_failure_after_the_base_moved_merges_the_base_first(tmp_home):
    # Drone tests the PR merged into its base. When the base moves and conflicts, CI fails before any code runs,
    # and Implement cannot fix that without the base: AwaitCI routes to Merge, which merges it and hands the
    # conflict to Implement.
    seen = []

    def impl(step, m, i, script):
        if script.visit("Implement") >= 2 and step == 0:
            seen.append("calc.py" in user_text(m) and "conflict" in user_text(m).lower())
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with forge_engine(tmp_home, forge_script(Implement=impl)) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        first = (await waiting_ci(e, rid))["sha"]
        e.forge.commit_to_branch(REPO, "main", {"calc.py": "def add(a, b):\n    return b + a  # upstream\n"})
        e.ci.script(first, ["failure"], ["clone"], {"clone": "CONFLICT (content): Merge conflict in calc.py"})
        e.ci.set_default("success")  # builds after the base is merged in pass
        assert (await e.wait(rid, timeout=180))["status"] == "succeeded", e.describe(rid)
        outcomes = [(ev["node_id"], ev["payload"]["outcome"]["context_updates"]) for ev in e.events(rid, "node_outcome")
                    if ev["node_id"] in ("AwaitCI", "Merge")]
        assert outcomes[0] == ("AwaitCI", {**outcomes[0][1], "ci.result": "stale_base"})
        assert outcomes[1][0] == "Merge" and outcomes[1][1]["merge.result"] == "conflict"
        assert seen == [True]
        assert e.forge.get_pr(REPO, e.c.storage.forge_runs.get(rid)["pr_number"]).merged


async def test_review_out_of_credit_pauses_and_continues_instead_of_failing_the_run(tmp_home):
    """A 402 during Review used to end the run as failed after its gate had passed (tsp-demo-mixed 33+1)."""
    from pydantic_ai.exceptions import ModelHTTPError

    calls_made = {"n": 0}

    def review(m, i):
        calls_made["n"] += 1
        if calls_made["n"] == 1:
            raise ModelHTTPError(status_code=402, model_name="m", body="no credit")
        return finish(i, decision="approve", findings=[], rationale="ok")

    script = forge_script()
    script.review = review
    async with forge_engine(tmp_home, script) as e:
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        pause = await e.wait_pause(rid, "provider_credit")
        assert pause["node_id"] == "Review" and "no credit" in pause["summary"]
        assert pause["actions"] == ["continue", "abort_run"]
        await service.resume(rid, "continue", "", pause["pause_id"])
        res = await e.wait(rid, timeout=120)
        assert res["status"] == "succeeded", e.describe(rid)
        assert calls_made["n"] == 2


async def test_continue_on_a_lock_conflict_merges_the_base_in(tmp_home):
    """Base and AuthorAcceptance both changed a locked path: a human decides once, and continue is not asked again
    (tsp-demo-mixed 38+1 looped on it)."""
    async with forge_engine(tmp_home, forge_script()) as e:
        e.ci.set_default("running")
        issue = e.forge.add_issue(REPO, "Add", ISSUE_BODY, ["factory/ready"])
        rid = await wait_run(e, issue.number)
        await waiting_ci(e, rid)
        branch = e.c.storage.forge_runs.get(rid)["branch"]
        mapping = e.forge.get_file(REPO, ".factory/acceptance/1.toml", branch)
        e.forge.commit_to_branch(REPO, "main", {".factory/acceptance/1.toml": mapping})  # the same change, upstream
        e.ci.finish_all("success")
        pause = await e.wait_pause(rid, "lock_conflict", timeout=120)
        assert ".factory/acceptance/1.toml" in pause["summary"]
        await service.resume(rid, "continue", "", pause["pause_id"])
        await e.wait_for(lambda: any(ev["node_id"] == "Merge" and ev["payload"]["outcome"]["context_updates"].get(
            "merge.result") == "updated" for ev in e.events(rid, "node_outcome")), 120)
        again = [w for w in e.c.storage.watchdog.list(rid) if w["signal"] == "lock_conflict"]
        assert len(again) == 1, e.describe(rid)
