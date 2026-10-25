"""A locked test that is itself wrong is repaired in place: the implementation is kept and the user is told."""

from __future__ import annotations

import pytest

from factory.engine import service
from factory.ports.coder import CoderResult, CoderTool
from factory.testing import make_python_repo
from tests.engine.fake_coder import OK, FakeCoder
from tests.engine.harness import Engine
from tests.engine.scripts import Script

pytestmark = pytest.mark.asyncio

OPENCODE = {"coder": {"engine": "opencode"}}

# test_bad passes `a` twice: it raises TypeError whatever add() does, so no implementation can satisfy it.
BROKEN = '''from calc import add


def test_add():
    assert add(2, 3) == 5


def test_bad():
    assert add(1, **{"a": 2}) == 3
'''
FIXED = BROKEN.replace('add(1, **{"a": 2})', 'add(1, **{"b": 2})')
MAPPING = '[criteria]\nAC1 = ["tests/test_calc.py::test_add", "tests/test_calc.py::test_bad"]\n'


class Defective(FakeCoder):
    """AuthorAcceptance locks a broken test; Implement says so; RepairTests fixes it (or does what `repair` says)."""

    broken, fixed = BROKEN, FIXED

    def __init__(self, repair=None, report=True):
        super().__init__()
        self.repair = repair
        self.report = report

    async def run(self, req, on_tool):
        if req.node_id == "AuthorAcceptance":
            result = await super().run(req, on_tool)
            work = req.sandbox.work_dir
            (work / "tests/test_calc.py").write_text(self.broken)
            key = next(p.stem for p in (work / ".factory/acceptance").glob("*.toml"))
            (work / ".factory/acceptance" / f"{key}.toml").write_text(MAPPING)
            return result
        if req.node_id == "Implement":
            result = await super().run(req, on_tool)
            if self.report:
                result.output = {**OK, "status": "PARTIAL_SUCCESS", "defective_tests": {
                    "tests/test_calc.py::test_bad": "add() gets `a` twice, so it raises TypeError"}}
            return result
        if req.node_id == "RepairTests":
            self.requests.append(req)
            work = req.sandbox.work_dir
            if self.repair:
                self.repair(work)
            else:
                (work / "tests/test_calc.py").write_text(self.fixed)
            tool = CoderTool("edit_file", {"filePath": "tests/test_calc.py"}, "ok", False)
            await on_tool(tool)
            return CoderResult(output={**OK, "notes": "test_bad passed `a` twice; it now passes `b`"},
                               tokens={"input": 50, "output": 5, "requests": 2}, tools=[tool])
        return await super().run(req, on_tool)


@pytest.fixture
def repo(tmp_path):
    return make_python_repo(tmp_path / "repo")


async def test_a_defective_locked_test_is_repaired_and_the_implementation_is_kept(tmp_home, repo):
    coder = Defective()
    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo), run_id="repair")
        res = await e.wait(rid)
        assert res["status"] == "succeeded", e.describe(rid)
        assert e.node_sequence(rid) == ["Start", "Plan", "AuthorAcceptance", "CheckRed", "Implement", "Verify",
                                        "RepairTests", "Implement", "Verify"]
        # Implement was entered again with its own work, not from the locked tests.
        assert (coder.requests[-1].sandbox.work_dir / "calc.py").exists()
        amended = e.events(rid, "lock_amended")[0]["payload"]
        assert amended["tests"] == ["tests.test_calc::test_bad"]
        assert 'add(1, **{"b": 2})' in amended["diff"] and 'add(1, **{"a": 2})' in amended["diff"]
        assert "raises TypeError" in amended["reasons"]["tests.test_calc::test_bad"]
        note = next(n for n in e.notifier.sent if n.signal == "test_repair")
        assert "Locked tests repaired" in note.title
        assert [r.node_id for r in coder.requests].count("RepairTests") == 1


async def test_a_repair_that_makes_the_test_pass_without_the_feature_is_refused(tmp_home, repo):
    def trivial(work):
        (work / "tests/test_calc.py").write_text(BROKEN.replace("from calc import add\n", "").replace(
            'assert add(1, **{"a": 2}) == 3', "assert True"))

    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": Defective(repair=trivial)}) as e:
        rid = await e.start(repo=str(repo), run_id="trivial")
        pause = await e.wait_pause(rid, "test_repair")
        assert "not red" in pause["summary"] or "vacuous" in pause["summary"], pause["summary"]
        assert not e.events(rid, "lock_amended")


async def test_a_repair_that_edits_an_implementation_file_is_refused(tmp_home, repo):
    def sneaky(work):
        (work / "tests/test_calc.py").write_text(FIXED)
        (work / "calc.py").write_text("def add(a, b):\n    return 0\n")

    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": Defective(repair=sneaky)}) as e:
        rid = await e.start(repo=str(repo), run_id="sneaky")
        pause = await e.wait_pause(rid, "test_repair")
        assert "not locked tests: calc.py" in pause["summary"]


async def test_implement_may_leave_the_code_alone_when_it_reports_a_defective_test(tmp_home, repo):
    """Told to change nothing but report the test, Implement must not be pushed to edit files first (tsp-demo-mixed 33+1)."""
    calls = {"n": 0}

    class Quiet(Defective):
        async def run(self, req, on_tool):
            if req.node_id == "Implement":
                calls["n"] += 1
                if calls["n"] == 3:  # the round after repair, nothing to add
                    return CoderResult(output=OK, tokens={"input": 1, "output": 1, "requests": 1})
                if calls["n"] == 2:  # reports the test again and touches no file
                    self.requests.append(req)
                    return CoderResult(output={**OK, "status": "PARTIAL_SUCCESS", "defective_tests": {
                        "tests/test_calc.py::test_bad": "add() gets `a` twice"}},
                        tokens={"input": 1, "output": 1, "requests": 1})
            return await super().run(req, on_tool)

    coder = Quiet(report=False)
    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo), run_id="quiet")
        res = await e.wait(rid)
        assert res["status"] == "succeeded", e.describe(rid)
        assert "RepairTests" in e.node_sequence(rid)
        assert not [p for p in e.events(rid, "watchdog") if "no_change" in str(p)]


async def test_a_test_that_keeps_failing_with_its_own_error_is_repaired_without_any_report(tmp_home, repo):
    """Implement never says the test is wrong (tsp-demo-mixed 33+1 would not); Factory sees the test's own TypeError
    in two Verify runs in a row and repairs it."""
    coder = Defective(report=False)
    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": coder}) as e:
        rid = await e.start(repo=str(repo), run_id="auto")
        try:
            res = await e.wait(rid, timeout=90)
        except TimeoutError:
            pytest.fail(e.describe(rid))
        assert res["status"] == "succeeded", e.describe(rid)
        assert e.node_sequence(rid) == ["Start", "Plan", "AuthorAcceptance", "CheckRed", "Implement", "Verify",
                                        "Implement", "Verify", "RepairTests", "Implement", "Verify"]
        amended = e.events(rid, "lock_amended")[0]["payload"]
        assert "fails with an error in the test itself: TypeError" in amended["reasons"]["tests.test_calc::test_bad"]


async def test_a_human_can_name_the_defective_test_when_the_model_will_not(tmp_home, repo):
    """The model sees the contradiction but leaves `defective_tests` empty (tsp-demo-mixed 38+1): the no_change
    pause answered with `defective: <test id> - <why>` has the test repaired."""
    class Wrong(Defective):
        broken = BROKEN.replace('add(1, **{"a": 2}) == 3', "add(1, 2) == 4")  # fails on its own assertion
        fixed = BROKEN.replace('add(1, **{"a": 2}) == 3', "add(1, 2) == 3")

    async with Engine(tmp_home, Script(), OPENCODE, coders={"opencode": Wrong(report=False)}) as e:
        rid = await e.start(repo=str(repo), run_id="human")
        pause = await e.wait_pause(rid, "no_change")
        await service.resume(rid, "steer",
                             "defective: tests/test_calc.py::test_bad - expects add(1, 2) == 4, which contradicts the goal", pause["pause_id"])
        res = await e.wait(rid, timeout=90)
        assert res["status"] == "succeeded", e.describe(rid)
        assert "RepairTests" in e.node_sequence(rid)
        assert e.events(rid, "defective_tests_marked")
