"""Phase 3: memory (spec Section 23.3)."""

from __future__ import annotations

import time

import pytest

from factory.engine import memory as mem
from factory.engine import service
from factory.testing import make_python_repo
from tests.engine.harness import Engine
from tests.engine.scripts import IMPLEMENTATION, Script, call, finish, outcome, user_text

pytestmark = pytest.mark.asyncio
JUDGES = {"judges": {"enabled": True}}


def looping_impl(marker="MEM-FIX"):
    def impl(step, m, i):
        time.sleep(0.12)
        if marker in user_text(m):
            from factory.testing import called

            if not called(m, "write_file", path="calc.py"):
                return call("write_file", path="calc.py", content=IMPLEMENTATION)
            return outcome(i)
        if step >= 60:
            return outcome(i, status="FAIL", failure_reason="never steered")
        return call("read_file", path="README.md")

    return impl


def judge_tier2_steers(prompts):
    def judge(role, m, i):
        prompts.append((role, "\n".join(str(getattr(p, "content", "")) for msg in m for p in msg.parts)))
        if role == "tier1":
            return finish(i, action="continue", rationale="unsure", confidence=0.3)
        return finish(i, action="steer", steering_message="MEM-FIX: write calc.py", rationale="loop",
                      confidence=0.9)

    return judge


async def test_tier2_resolution_becomes_candidate_then_confirmed_then_tier0(tmp_home, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    prompts: list = []
    script = Script(Implement=looping_impl())
    script.judge = judge_tier2_steers(prompts)
    async with Engine(tmp_home, script, config=JUDGES) as e:
        a = await e.start(repo=str(repo), run_id="mem-a")
        assert (await e.wait(a))["status"] == "succeeded"
        records = e.c.storage.memory.list()
        assert len(records) == 1 and records[0]["status"] == "candidate" and records[0]["successes"] == 1

        b = await e.start(repo=str(repo), run_id="mem-b")
        assert (await e.wait(b))["status"] == "succeeded"
        tier1_b = [p for r, p in prompts if r == "tier1"][-1]
        assert "UNCONFIRMED candidate" in tier1_b and "MEM-FIX" in tier1_b
        record = e.c.storage.memory.list()[0]
        assert record["status"] == "confirmed" and record["successes"] == 2

        before = len([c for c in script.calls if c[0] in ("tier1", "tier2")])
        c = await e.start(repo=str(repo), run_id="mem-c")
        assert (await e.wait(c))["status"] == "succeeded"
        assert len([c_ for c_ in script.calls if c_[0] in ("tier1", "tier2")]) == before  # zero judge calls
        v = [v for v in e.c.storage.verdicts.list("mem-c")]
        assert [x["tier"] for x in v] == [0] and v[0]["memory_ids_used"] == [record["id"]]


async def test_confirmed_abort_is_never_applied_by_tier0(tmp_home, tmp_path):
    repo = make_python_repo(tmp_path / "repo")
    prompts: list = []
    script = Script(Implement=looping_impl())
    script.judge = judge_tier2_steers(prompts)
    async with Engine(tmp_home, script, config=JUDGES) as e:
        scope = service.repo_scope(repo, "x")
        e.c.storage.memory.insert({"scope": scope, "signature": "loop:read_file:987fc77c5ab3", "signal": "loop",
                                   "resolution": {"action": "abort_run", "steering_message": ""},
                                   "status": "confirmed", "successes": 5, "failures": 0}, "seed")
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        assert all(v["tier"] != 0 for v in e.c.storage.verdicts.list(rid))
        assert any(r == "tier1" for r, _ in prompts)


async def test_human_only_signals_never_touch_memory(tmp_home, tmp_path):
    repo = make_python_repo(tmp_path / "repo")

    def impl(step, m, i):
        if step == 0:
            return call("write_file", path="calc.py", content="def add(a, b):\n    return 0\n")
        return outcome(i)

    async with Engine(tmp_home, Script(Implement=impl), config={**JUDGES, "rounds": {"default": 1}}) as e:
        scope = service.repo_scope(repo, "x")
        e.c.storage.memory.insert({"scope": scope, "signature": "round_cap", "signal": "round_cap",
                                   "resolution": {"action": "continue"}, "status": "confirmed",
                                   "successes": 9}, "seed")
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "round_cap")  # not resolved by the confirmed record
        await service.resume(rid, "abort_run", "", pause["pause_id"])
        await e.wait(rid)
        assert [m["signature"] for m in e.c.storage.memory.list()] == ["round_cap"]


async def test_retirement_and_scopes(tmp_home, tmp_path):
    async with Engine(tmp_home, Script()) as e:
        rid = mem.record_candidate("project:a", "loop", "sig", {"action": "steer", "steering_message": "m"},
                                   "human", "r", "n", "", "k1")
        mem.record_outcome("project:a", "sig", "resolved", "k2")
        assert mem.lookup_confirmed("project:a", "sig")["id"] == rid
        assert mem.lookup_confirmed("project:b", "sig") is None  # scoped to its project
        for i in range(4):
            mem.record_outcome("project:a", "sig", "recurred", f"k3{i}")
        assert e.c.storage.memory.get(rid)["status"] == "retired"
        assert mem.lookup_confirmed("project:a", "sig") is None
        assert mem.candidates("project:a", "sig") == []

        for p in ("project:x", "project:y"):
            mem.record_candidate(p, "loop", "g", {"action": "steer"}, "human", "r", "n", "", f"c-{p}")
            mem.record_outcome(p, "g", "resolved", f"o-{p}")
        assert e.c.storage.memory.lookup("global", "g", ("candidate",)) is None
        mem.record_candidate("project:z", "loop", "g", {"action": "steer"}, "human", "r", "n", "", "c-z")
        mem.record_outcome("project:z", "g", "resolved", "o-z")
        promoted = e.c.storage.memory.lookup("global", "g", ("candidate",))
        assert promoted is not None
        assert [c["scope"] for c in mem.candidates("project:new", "g")] == ["global"]
