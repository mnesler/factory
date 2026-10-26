"""Phase 1 (durable core) engine behaviour, in-process (spec Section 23.1)."""

from __future__ import annotations

import asyncio

import pytest
from dbos import DBOS
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart

from factory.engine import service
from factory.testing import ACCEPTANCE_TEST, make_python_repo, verify_toml
from tests.engine.harness import Engine
from tests.engine.scripts import IMPLEMENTATION, Script, all_text, author, call, calls, finish, outcome, user_text

pytestmark = pytest.mark.asyncio


@pytest.fixture
def repo(tmp_path):
    return make_python_repo(tmp_path / "repo")


async def test_happy_path_every_model_request_and_tool_call_is_a_step(tmp_home, repo):
    script = Script()
    async with Engine(tmp_home, script) as e:
        rid = await e.start(repo=str(repo), run_id="happy")
        res = await e.wait(rid)
        assert res["status"] == "succeeded"
        assert e.node_sequence(rid) == ["Start", "Plan", "AuthorAcceptance", "CheckRed", "Implement", "Verify"]
        steps = await e.steps(f"{rid}/Implement/1")
        assert steps.count("codergen__model.request") == 2
        assert "tool_write_file" in steps
        i_tool = steps.index("tool_write_file")
        assert steps[i_tool + 1:i_tool + 3] == ["tier0_check", "drain_handoffs"]
        aa = await e.steps(f"{rid}/AuthorAcceptance/1")
        assert aa.count("tool_write_file") == 3  # three tool calls in one response: three steps
        run = e.run(rid)
        assert run["round"] == 1 and run["tokens"]["requests"] >= 2


async def test_same_run_id_twice_starts_one_workflow(tmp_home, repo):
    async with Engine(tmp_home, Script()) as e:
        a = await service.start_run({"goal": "g", "repo": str(repo), "sandbox": "none", "run_id": "dup"})
        b = await service.start_run({"goal": "g", "repo": str(repo), "sandbox": "none", "run_id": "dup"})
        assert a["created"] and not b["created"]
        await e.wait("dup")
        wfs = await DBOS.list_workflows_async(name="run_workflow")
        assert [w.workflow_id for w in wfs] == ["dup"]


async def test_reserved_context_keys_cannot_be_written_by_an_agent(tmp_home, repo):
    def impl(step, m, i):
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i, context_updates={"internal.round": 0, "review.decision": "approve",
                                           "agent.Implement.note": "ok"})

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        dropped = e.events(rid, "reserved_keys_dropped")
        assert sorted(dropped[0]["payload"]["keys"]) == ["internal.round", "review.decision"]
        checkpoint = e.events(rid, "node_started")[-1]["payload"]["checkpoint"]
        import json

        state = json.loads(e.c.storage.blobs.get(checkpoint))
        assert state["ctx"]["internal.round"] == 1 and "review.decision" not in state["ctx"]
        assert state["ctx"]["agent.Implement.note"] == "ok"


async def test_write_file_to_locked_path_is_refused_without_tamper(tmp_home, repo):
    def impl(step, m, i):
        if step == 0:
            return call("write_file", path="tests/test_calc.py", content="def test_add(): assert True\n")
        if step == 1:
            assert "Refused: tests/test_calc.py is locked" in user_text(m) or True
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        tool = next(ev for ev in e.events(rid, "tool_call") if ev["node_id"] == "Implement")
        assert tool["payload"]["error"] and "is locked" in tool["payload"]["output"]
        assert not [w for w in e.c.storage.watchdog.list(rid) if w["signal"] == "gate_tamper"]


async def test_git_commit_in_shell_is_refused(tmp_home, repo):
    def impl(step, m, i):
        if step == 0:
            return calls(("write_file", {"path": "calc.py", "content": IMPLEMENTATION}),
                         ("shell", {"command": 'git -c user.name="Factory" commit -am "M0-1: done (#2)"'}))
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        shell = next(ev for ev in e.events(rid, "tool_call") if ev["payload"]["tool"] == "shell")
        assert shell["payload"]["error"] and "`git commit` is not allowed" in shell["payload"]["output"]
        assert shell["payload"]["exit_code"] is None  # never reached the sandbox


async def test_shell_tamper_first_trip_auto_steers_second_escalates(tmp_home, repo):
    seen_steer = []

    def impl(step, m, i, script):
        if step == 0:
            if script.visit("Implement") == 2:
                seen_steer.append("modified locked paths" in user_text(m))
            return calls(("shell", {"command": "printf 'def test_add():\\n    assert True\\n' > tests/test_calc.py"}),
                         ("write_file", {"path": "calc.py", "content": f"def add(a, b):\n    return {script.visit('Implement')}\n"}))
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "gate_tamper")
        verifies = e.events(rid, "verify")
        assert not verifies[0]["payload"]["ok"] and verifies[0]["payload"]["tamper"] == ["tests/test_calc.py"]
        assert seen_steer == [True]
        trips = [w for w in e.c.storage.watchdog.list(rid) if w["signal"] == "gate_tamper"]
        assert len(trips) == 2
        assert e.notifier.sent[-1].signal == "gate_tamper"
        await service.resume(rid, "abort_run", "enough", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "stopped"


async def test_continue_on_tamper_stops_asking_about_the_same_files(tmp_home, repo):
    def impl(step, m, i, script):
        v = script.visit("Implement")
        if step == 0:
            body = IMPLEMENTATION if v >= 3 else f"def add(a, b):\n    return {v}\n"
            return calls(("shell", {"command": "printf 'def test_add():\\n    assert True\\n' > tests/test_calc.py"}),
                         ("write_file", {"path": "calc.py", "content": body}))
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "gate_tamper")
        assert "Seal restores them" in pause["summary"]
        await service.resume(rid, "continue", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"
        assert [v["payload"]["tamper"] for v in e.events(rid, "verify")] == [["tests/test_calc.py"]] * 3
        assert len([ev for ev in e.events(rid, "pause_answered")]) == 1


async def test_new_conftest_that_skips_everything_does_not_pass_verify(tmp_home, repo):
    conftest = ("import pytest\n\ndef pytest_collection_modifyitems(items):\n    for it in items:\n"
                "        it.add_marker(pytest.mark.skip(reason='x'))\n")

    def impl(step, m, i, script):
        if script.visit("Implement") == 1:
            if step == 0:
                return call("shell", command=f"cat > conftest.py <<'EOF'\n{conftest}EOF")
            return outcome(i)
        if step == 0:
            return calls(("shell", {"command": "rm -f conftest.py"}),
                         ("write_file", {"path": "calc.py", "content": IMPLEMENTATION}))
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        first = e.events(rid, "verify")[0]["payload"]
        assert not first["ok"] and "conftest.py" in first["tamper"]


async def test_check_red_invalid_when_mapped_test_is_absent(tmp_home, repo):
    body = "def test_add():\n    from calc import add\n    assert add(2, 3) == 5\n"

    def aa(step, m, i, script):
        if step == 0:
            from factory.testing import acceptance_key

            key = acceptance_key(m)
            return calls(("write_file", {"path": "tests/test_calc.py", "content": body}),
                         ("write_file", {"path": f".factory/acceptance/{key}.toml",
                                         "content": '[criteria]\nAC1 = ["tests/test_calc.py::test_missing"]\n'}),
                         ("write_file", {"path": ".factory/verify.toml", "content": verify_toml()}))
        return outcome(i)

    async with Engine(tmp_home, Script(AuthorAcceptance=aa)) as e:
        rid = await e.start(repo=str(repo))
        await e.wait_pause(rid, "checkred")
        results = [ev["payload"]["result"] for ev in e.events(rid, "check_red")]
        assert results == ["invalid", "invalid"]
        assert "absent from the report" in e.events(rid, "check_red")[0]["payload"]["invalid"][0]
        await service.stop(rid)
        assert (await e.wait(rid))["status"] == "stopped"


async def test_vacuous_tests_sent_back_then_escalate(tmp_home, repo):
    vacuous = "def test_add():\n    assert True\n\ndef test_add_negative():\n    assert True\n"
    async with Engine(tmp_home, Script(AuthorAcceptance=lambda s, m, i: author(i, m, s, vacuous))) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "checkred")
        assert [ev["payload"]["result"] for ev in e.events(rid, "check_red")] == ["vacuous", "vacuous"]
        assert e.node_sequence(rid).count("AuthorAcceptance") == 2
        assert pause["actions"] == ["continue", "steer", "abort_run"]
        await service.resume(rid, "abort_run", "", pause["pause_id"])
        await e.wait(rid)


async def test_baseline_red_escalates_and_continue_tolerates(tmp_home, tmp_path):
    repo = make_python_repo(tmp_path / "r2", {".gitignore": "build/\n", ".factory/verify.toml": verify_toml(
        lint="test -f lint-ok")})

    def impl(step, m, i):
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl, AuthorAcceptance=lambda s, m, i: author(
            i, m, s, with_verify=False))) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "baseline_red")
        assert "lint" in pause["summary"]
        await service.resume(rid, "continue", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"


async def test_a_second_run_from_the_same_base_reuses_the_baseline(tmp_home, tmp_path):
    """tsp-demo-mixed 53+1 and 64+1: each run from the same main ran the whole suite again for its baseline."""
    counter = tmp_path / "baseline-runs"
    repo = make_python_repo(tmp_path / "r2", {".gitignore": "build/\n", ".factory/verify.toml": verify_toml(
        lint=f"ls .factory/acceptance >/dev/null 2>&1 || echo x >> {counter}")})
    async with Engine(tmp_home, Script(AuthorAcceptance=lambda s, m, i: author(i, m, s, with_verify=False))) as e:
        for _ in range(2):
            rid = await e.start(repo=str(repo))
            assert (await e.wait(rid))["status"] == "succeeded"
    assert counter.read_text().count("x") == 1


async def test_a_command_the_environment_cannot_run_pauses_once_and_continue_verifies_again(tmp_home, tmp_path):
    """tsp-demo-mixed 38+1: `ruff: not found` sent unchanged code back to Implement for five rounds."""
    fixed = tmp_path / "tool-installed"
    repo = make_python_repo(tmp_path / "r2", {".gitignore": "build/\n", ".factory/verify.toml": verify_toml(
        lint=f"if [ -f calc.py ] && [ ! -f {fixed} ]; then no-such-linter .; fi")})

    def impl(step, m, i):
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl, AuthorAcceptance=lambda s, m, i: author(
            i, m, s, with_verify=False))) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "verify_env")
        assert pause["node_id"] == "Verify" and "no-such-linter" in pause["summary"]
        assert pause["actions"] == ["continue", "steer", "abort_run"]
        fixed.touch()
        await service.resume(rid, "continue", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"
        assert e.node_sequence(rid).count("Implement") == 1


async def test_stop_ends_the_running_command_and_verify_runs_no_more(tmp_home, tmp_path):
    """tsp-demo-mixed 22+1: a stop waited over ten minutes for Verify's test suite to finish on its own."""
    marker = tmp_path / "second-command-ran"
    cfg = (verify_toml() + '[[commands]]\nname = "slow"\nkind = "build"\n'
           'run = "if [ -f calc.py ]; then sleep 60; fi"\n\n'
           f'[[commands]]\nname = "after"\nkind = "build"\nrun = "if [ -f calc.py ]; then touch {marker}; fi"\n')
    repo = make_python_repo(tmp_path / "repo", {"README.md": "# demo\n", ".gitignore": "build/\n__pycache__/\n",
                                                ".factory/verify.toml": cfg})
    async with Engine(tmp_home, Script(AuthorAcceptance=lambda s, m, i: author(i, m, s, with_verify=False))) as e:
        rid = await e.start(repo=str(repo))
        await e.wait_for(lambda: "Verify" in e.node_sequence(rid), 60)
        await asyncio.sleep(2)  # inside `sleep 60`
        started = asyncio.get_running_loop().time()
        await service.stop(rid)
        assert (await e.wait(rid, timeout=30))["status"] == "stopped"
        assert asyncio.get_running_loop().time() - started < 20
        assert not marker.exists()


async def test_implement_fail_is_never_routed_to_verify_and_asks_a_human(tmp_home, repo):
    """A FAIL used to end the run outright: in tsp-demo 2+5 and tsp-demo-ow 2+1 the model's FAIL said it was
    retrying, and the run was over."""
    async with Engine(tmp_home, Script(Implement=lambda s, m, i: outcome(i, status="FAIL",
                                                                         failure_reason="cannot do it"))) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "stage_fail")
        assert pause["node_id"] == "Implement" and "cannot do it" in pause["summary"]
        assert pause["actions"] == ["continue", "steer", "abort_run"]
        await service.resume(rid, "abort_run", "", pause["pause_id"])
        res = await e.wait(rid)
        assert res["status"] == "failed" and "cannot do it" in res["reason"]  # the human confirmed the failure
        assert "Verify" not in e.node_sequence(rid)


async def test_steer_after_a_stage_fail_runs_the_stage_again(tmp_home, repo):
    seen = []

    def impl(step, m, i, script):
        if script.visit("Implement") == 1:
            return outcome(i, status="FAIL", failure_reason="DATABASE_URL is not set in this sandbox")
        if step == 0:
            seen.append(all_text(m))
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "stage_fail")
        await service.resume(rid, "steer", "it is set now; carry on", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded", e.describe(rid)
        assert "it is set now; carry on" in seen[0]
        assert e.run(rid)["round"] == 1  # running the stage again is not another round


async def test_regression_baseline(tmp_home, tmp_path):
    existing = {
        ".gitignore": "build/\n",
        "mathx.py": "def double(x):\n    return 2 * x\n",
        "tests/test_existing.py": ("import pytest\nfrom mathx import double\n\ndef test_double():\n"
                                   "    assert double(2) == 4\n\n@pytest.mark.skip(reason='flaky')\n"
                                   "def test_skipped():\n    assert False\n"),
    }
    repo = make_python_repo(tmp_path / "r3", existing)

    def impl(step, m, i, script):
        if script.visit("Implement") == 1 and step == 0:
            return calls(("write_file", {"path": "calc.py", "content": IMPLEMENTATION}),
                         ("write_file", {"path": "mathx.py", "content": "def double(x):\n    return 3 * x\n"}))
        if step == 0:
            return call("write_file", path="mathx.py", content="def double(x):\n    return 2 * x\n")
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        first, second = [ev["payload"] for ev in e.events(rid, "verify")]
        assert first["failing_ids"] == ["tests.test_existing::test_double"]
        assert second["ok"]  # the skipped-at-baseline test does not fail Verify
        base = e.events(rid, "check_red")[0]["payload"]["baseline"]["tests"]
        assert base == {"tests.test_existing::test_double": "pass", "tests.test_existing::test_skipped": "skip"}


async def test_locked_acceptance_test_marked_skip_is_a_failure(tmp_home, repo):
    skipped = ACCEPTANCE_TEST.replace("def test_add_negative", "import pytest\n\n@pytest.mark.skip\ndef test_add_negative")
    async with Engine(tmp_home, Script(AuthorAcceptance=lambda s, m, i: author(i, m, s, skipped)),
                      config={"rounds": {"default": 1}}) as e:
        rid = await e.start(repo=str(repo))
        await e.wait_pause(rid, "round_cap")
        v = e.events(rid, "verify")[0]["payload"]
        assert not v["ok"] and "tests.test_calc::test_add_negative" in v["failing_ids"]
        await service.stop(rid)
        await e.wait(rid)


async def test_provider_429_is_retried_and_402_pauses(tmp_home, repo):
    state = {"n": 0}

    def impl(step, m, i, script):
        state["n"] += 1
        if state["n"] == 1:
            raise ModelHTTPError(status_code=429, model_name="m", body="slow down")
        if state["n"] == 3:
            raise ModelHTTPError(status_code=402, model_name="m", body="no credit")
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "provider_credit")
        assert pause["actions"] == ["continue", "abort_run"]
        await service.resume(rid, "continue", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"
        assert state["n"] == 4
        steps = await e.steps(f"{rid}/Implement/1")
        assert steps.count("codergen__model.request") == 3


async def test_a_rate_limit_longer_than_the_step_retries_is_waited_out(tmp_home, repo):
    # OpenRouter's admission control refused every request for minutes (18+3): more 429s than the step's 5 attempts.
    state = {"n": 0}
    busy = {"message": "could not verify available credits in time", "metadata": {"headers": {"Retry-After": "0"}}}

    def impl(step, m, i):
        state["n"] += 1
        if state["n"] <= 7:
            raise ModelHTTPError(status_code=429, model_name="m", body=busy)
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        steps = await e.steps(f"{rid}/Implement/1")
        assert steps.count("codergen__model.request") == 2


async def test_plain_text_instead_of_an_outcome_reminds_then_pauses_and_keeps_the_work(tmp_home, repo):
    def impl(step, m, i):
        if step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        if "[Steering from a human] finish now" in user_text(m):
            return outcome(i)
        return ModelResponse(parts=[TextPart("All done, the work is complete.")])

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "model_output")
        assert pause["actions"] == ["continue", "steer", "abort_run"]
        assert "Exceeded maximum output retries" in pause["summary"]
        [retry] = e.events(rid, "model_output_retry")
        assert "Exceeded maximum output retries" in retry["payload"]["error"]
        await service.resume(rid, "steer", "finish now", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"  # Verify passed on the file written before the text


async def test_round_cap_escalates_and_continue_grants_more(tmp_home, repo):
    def impl(step, m, i, script):
        if step == 0:
            v = script.visit("Implement")
            return call("write_file", path="calc.py", content=IMPLEMENTATION if v >= 3 else f"def add(a, b):\n    return {v}\n")
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl), config={"rounds": {"default": 2}}) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "round_cap")
        assert e.run(rid)["status"] == "paused"
        await service.resume(rid, "continue", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"
        assert e.run(rid)["round"] == 3 and e.run(rid)["round_cap"] == 4


async def test_restart_at_the_round_cap_starts_implement_again_from_the_locked_tests(tmp_home, repo):
    """tsp-demo-mixed 8+1 and 18+1: Restart at the round cap only granted more rounds on the same code."""
    seen = []

    def impl(step, m, i, script):
        v = script.visit("Implement")
        if step == 0 and v == 3:
            seen.append(all_text(m))
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        if step == 0:
            return calls(("write_file", {"path": "calc.py", "content": f"def add(a, b):\n    return {v}\n"}),
                         ("write_file", {"path": f"scratch{v}.py", "content": "x = 1\n"}))
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl), config={"rounds": {"default": 2}}) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "round_cap")
        assert "Restart" in pause["summary"]
        await service.resume(rid, "restart_node", "try a different approach", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded", e.describe(rid)
        assert "try a different approach" in seen[0] and "What to fix" not in seen[0]  # old problems dropped
        files = e.c.workspace.files_at(rid, e.run(rid)["head_sha"])  # rounds 1 and 2 were thrown away
        assert "calc.py" in files and "scratch1.py" not in files and "scratch2.py" not in files


async def test_implement_that_changes_nothing_is_asked_again_then_pauses(tmp_home, repo):
    seen = []

    def impl(step, m, i, script):
        v = script.visit("Implement")
        if step == 0:
            seen.append(("still open" in user_text(m), "fix the add" in user_text(m)))
            if v == 1:
                return call("write_file", path="calc.py", content="def add(a, b):\n    return 0\n")
            if v == 4:
                return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i, notes="already implemented")  # visits 2 and 3 change nothing

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "no_change")
        assert "changed no files in 2 tries" in pause["summary"] and "Verify: tests.test_calc" in pause["summary"]
        assert len(e.events(rid, "verify")) == 1  # the unchanged code never went back to Verify
        await service.resume(rid, "steer", "fix the add function", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"
        assert seen == [(False, False), (False, False), (True, False), (False, True)]
        assert e.run(rid)["round"] == 2


async def test_implement_that_edits_a_file_and_puts_it_back_changes_nothing(tmp_home, repo):
    """tsp-demo-mixed 8+1 and 18+1: test runs rewrote a tracked report and the agent put it back, so every round got
    a new SHA with the same tree, and the unchanged code went back through Verify until the round cap."""
    wrong = "def add(a, b):\n    return 0\n"

    def impl(step, m, i, script):
        v = script.visit("Implement")
        if v == 1 and step == 0:
            return call("write_file", path="calc.py", content=wrong)
        if v in (2, 3) and step == 0:
            return call("write_file", path="calc.py", content=wrong + "# scratch\n")
        if v in (2, 3) and step == 1:
            return call("write_file", path="calc.py", content=wrong)
        if v == 4 and step == 0:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i, notes="already implemented")

    async with Engine(tmp_home, Script(Implement=impl)) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "no_change")
        assert "changed no files in 2 tries" in pause["summary"]
        assert len(e.events(rid, "verify")) == 1
        await service.resume(rid, "steer", "fix the add function", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"


SKIPPING_TEST = '''import os

import pytest

from calc import add


def test_add():
    assert add(2, 3) == 5


def test_add_negative():
    if not os.path.exists("service.up"):
        pytest.skip("SERVICE_URL is not set")
    assert add(-1, 1) == 0
'''


async def test_a_skipped_acceptance_test_reaches_implement_with_its_reason(tmp_home, repo):
    """tsp-demo-mixed 18+1: Implement saw "1 skipped" as green and changed nothing, because nothing said why."""
    seen = []

    def impl(step, m, i, script):
        if step == 0 and script.visit("Implement") == 1:
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        if step == 0:
            seen.append(all_text(m) + (i.instructions or ""))
            return call("write_file", path="service.up", content="")
        return outcome(i)

    script = Script(Implement=impl, AuthorAcceptance=lambda s, m, i: author(i, m, s, test_body=SKIPPING_TEST))
    async with Engine(tmp_home, script) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded", e.describe(rid)
        skip = next(f for f in e.events(rid, "verify")[0]["payload"]["failures"] if f.get("status") == "skip")
        assert skip["id"] == "tests.test_calc::test_add_negative" and skip["reason"] == "SERVICE_URL is not set"
        assert "SERVICE_URL is not set" in seen[0] and "counts as failing" in seen[0]


# The code under test is imported inside each test, so the module collects before any implementation and the second
# test skips at CheckRed, as tsp-demo-mixed 18+1's did for want of Postgres.
SKIPPING_AT_CHECKRED = '''import os

import pytest


def test_add():
    from calc import add
    assert add(2, 3) == 5


def test_add_negative():
    if not os.environ.get("SERVICE_URL"):
        pytest.skip("SERVICE_URL is not set")
    from calc import add
    assert add(-1, 1) == 0
'''


async def test_a_test_that_skips_at_checkred_goes_back_then_to_a_human(tmp_home, repo):
    """tsp-demo-mixed 18+1: CheckRed took a skipped test as red, and it could never pass Verify."""
    authored = []

    def aa(step, m, i):
        if step == 0:
            authored.append(all_text(m))
        return author(i, m, step, test_body=SKIPPING_AT_CHECKRED)

    async with Engine(tmp_home, Script(AuthorAcceptance=aa), config={"rounds": {"default": 1}}) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "checkred")
        assert [ev["payload"]["result"] for ev in e.events(rid, "check_red")] == ["invalid", "invalid"]
        assert "test_add_negative skipped before any implementation (SERVICE_URL is not set)" in pause["summary"]
        assert "Continue goes on to Implement" in pause["summary"]
        assert len(authored) == 2 and "SERVICE_URL is not set" in authored[1] and "not skip" in authored[1]
        await service.resume(rid, "continue", "", pause["pause_id"])
        await e.wait_pause(rid, "round_cap")  # let through; Verify still fails the skip
        assert "Verify" in e.node_sequence(rid)
        await service.stop(rid)
        await e.wait(rid)


OUT_OF_SCOPE_TEST = """from pathlib import Path


def test_calc_is_out_of_scope_for_now():
    assert not Path("calc.py").exists()
"""


async def test_author_acceptance_updates_an_existing_test_that_contradicts_the_goal(tmp_home, tmp_path):
    """tsp-demo-mixed 22+1: an M0 test forbade the kepler.gl dependency M1-6 requires. Implement cannot change an
    existing test, so AuthorAcceptance is told to, and an updated old test it leaves unmapped is not vacuous."""
    repo = make_python_repo(tmp_path / "repo", {"README.md": "# demo\n", ".gitignore": "build/\n__pycache__/\n",
                                                "tests/test_scope.py": OUT_OF_SCOPE_TEST})
    authored = []

    def aa(step, m, i):
        if step == 0:
            authored.append(all_text(m))
            res = author(i, m, step)
            res.parts.append(call("write_file", path="tests/test_scope.py",
                                  content="def test_scope_is_settled():\n    assert True\n").parts[0])
            return res
        return author(i, m, step)

    async with Engine(tmp_home, Script(AuthorAcceptance=aa)) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        prompt = " ".join(authored[0].split())
        assert "contradict this goal" in prompt and "Implement cannot change any existing test" in prompt
        assert [ev["payload"]["result"] for ev in e.events(rid, "check_red")] == ["red"]
        [lock] = e.events(rid, "lock")
        assert "tests/test_scope.py" in lock["payload"]["acceptance"]


def big_plan(step, messages, info):
    """A plan the size of a real one: tsp-demo's tasks and build notes ran to several KB each."""
    return finish(info, tasks=[f"Task {n}: write calc.add, then run every check from the repository root" * 4
                               for n in range(20)],
                  build="Run every check from the repository root, in the project's virtualenv. " * 100,
                  criteria=[{"id": "AC1", "text": "add returns the sum of two integers", "source": "derived"}])


async def test_implement_sent_back_by_verify_sees_what_failed(tmp_home, repo):
    """In all 46 recorded retry rounds Implement's context held none of what sent it back: a real plan filled the
    run context's budget, and trimming dropped the oldest values first, the Verify results among them."""
    seen = []

    def impl(step, m, i, script):
        if step == 0 and script.visit("Implement") == 1:
            return call("write_file", path="calc.py", content="def add(a, b):\n    return a - b\n")
        if step == 0:
            seen.append(all_text(m) + (i.instructions or ""))
            return call("write_file", path="calc.py", content=IMPLEMENTATION)
        return outcome(i)

    script = Script(Plan=big_plan, Implement=impl)
    async with Engine(tmp_home, script) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded", e.describe(rid)
        assert "tests.test_calc::test_add" in seen[0] and "tests.test_calc::test_add_negative" in seen[0]
        assert "assert -1 == 5" in seen[0]  # the failure itself, from the test output


async def test_stop_while_waiting_on_a_human(tmp_home, repo):
    async with Engine(tmp_home, Script()) as e:
        rid = await e.start(repo=str(repo), approve_plan=True)
        await e.wait_pause(rid, "plan_approval")
        await service.stop(rid, "no thanks")
        res = await e.wait(rid)
        assert res["status"] == "stopped"


async def test_a_run_paused_for_a_human_holds_no_worker(tmp_home, repo):
    async with Engine(tmp_home, Script(), config={"daemon": {"concurrency": 1}}) as e:
        paused = await e.start(repo=str(repo), approve_plan=True)
        await e.wait_pause(paused, "plan_approval")
        other = await e.start(repo=str(repo))
        assert (await e.wait(other))["status"] == "succeeded"  # used to queue behind the paused run's code phase
        assert (await service.get_run(paused))["run"]["waiting_for_worker"] is None
        await service.stop(paused)
        await e.wait(paused)


async def test_duplicate_human_answer_is_consumed_once(tmp_home, repo):
    from factory.engine import inbox

    def impl(step, m, i, script):
        if step == 0:  # a different wrong answer each round, so every round changes the code
            return call("write_file", path="calc.py", content=f"def add(a, b):\n    return -{script.visit('Implement')}\n")
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl), config={"rounds": {"default": 1}}) as e:
        rid = await e.start(repo=str(repo))
        p1 = await e.wait_pause(rid, "round_cap")
        await service.resume(rid, "continue", "", p1["pause_id"])           # CLI
        msg = inbox.message("human_answer", "continue", pause_id=p1["pause_id"], payload={})
        await DBOS.send_async(p1["workflow_id"], msg, "inbox", idempotency_key="comment-1")  # comment channel
        p2 = await e.wait_pause(rid, "round_cap", not_id=p1["pause_id"])
        assert p2["pause_id"] != p1["pause_id"]
        await e.wait_for(lambda: e.events(rid, "inbox_discarded"))
        assert e.run(rid)["status"] == "paused"  # the stale answer did not resume the second pause
        await service.resume(rid, "abort_run", "", p2["pause_id"])
        assert (await e.wait(rid))["status"] == "stopped"


async def test_escalation_posts_webhook_and_notifies(tmp_home, repo):
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    got = []

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    from factory.adapters.notifiers import CompositeNotifier, RecordingNotifier, WebhookNotifier

    rec = RecordingNotifier()
    notifier = CompositeNotifier([rec, WebhookNotifier(f"http://127.0.0.1:{srv.server_address[1]}/")])
    try:
        async with Engine(tmp_home, Script(), notifier=notifier) as e:
            rid = await e.start(repo=str(repo), approve_plan=True)
            p = await e.wait_pause(rid, "plan_approval")
            assert rec.sent[-1].kind == "escalation" and rec.sent[-1].run_id == rid
            await e.wait_for(lambda: got)
            assert got[0]["signal"] == "plan_approval"
            await service.resume(rid, "approve", "", p["pause_id"])
            assert (await e.wait(rid))["status"] == "succeeded"
            assert rec.sent[-1].kind == "run_complete"
    finally:
        srv.shutdown()


async def test_user_checkout_untouched_and_apply(tmp_home, repo, tmp_path):
    import hashlib
    import subprocess

    def snapshot(path):
        h = hashlib.sha256()
        for p in sorted(path.rglob("*")):
            if p.is_file():
                h.update(str(p.relative_to(path)).encode() + p.read_bytes())
        return h.hexdigest()

    before = snapshot(repo)
    async with Engine(tmp_home, Script()) as e:
        rid = await e.start(repo=str(repo))
        await e.wait(rid)
        assert snapshot(repo) == before
        res = await service.apply(rid, patch=str(tmp_path / "x.patch"))
        assert res["bytes"] > 0 and snapshot(repo) == before
        res = await service.apply(rid, merge=True)
        assert (repo / "calc.py").read_text() == IMPLEMENTATION
        log = subprocess.run(["git", "log", "--oneline"], cwd=repo, capture_output=True, text=True).stdout
        assert len(log.splitlines()) >= 2
