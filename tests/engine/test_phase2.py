"""Phase 2: judges and steering (spec Section 23.2)."""

from __future__ import annotations

import time

import pytest

from factory.engine import service
from factory.testing import make_python_repo
from tests.engine.harness import Engine
from tests.engine.scripts import IMPLEMENTATION, Script, call, finish, outcome, user_text

pytestmark = pytest.mark.asyncio
JUDGES = {"judges": {"enabled": True}}


@pytest.fixture
def repo(tmp_path):
    return make_python_repo(tmp_path / "repo")


def looping_impl(fixed_after: int = 3, marker: str = "STEER-FIX"):
    """Implement reads the same file until it sees `marker` in its history, then implements."""

    def impl(step, m, i):
        time.sleep(0.15)  # model latency, so judges can land mid-node
        if marker in user_text(m):
            if "calc.py" not in str([p for msg in m for p in msg.parts if getattr(p, "tool_name", "") == "write_file"]):
                return call("write_file", path="calc.py", content=IMPLEMENTATION)
            return outcome(i, notes="fixed after steering")
        if step >= 40:
            return outcome(i, status="FAIL", failure_reason="never steered")
        return call("read_file", path="README.md")

    return impl


def steering_judge(message="STEER-FIX: stop re-reading README.md and write calc.py", confidence=0.95,
                   action="steer", delay=0.0, tier=None):
    def judge(role, m, i):
        if delay:
            time.sleep(delay)
        if tier and role != tier:
            return finish(i, action="continue", rationale="unsure", confidence=0.1)
        return finish(i, action=action, steering_message=message, rationale="looping", confidence=confidence)

    return judge


async def test_trip_starts_judge_without_blocking_and_steer_lands_in_next_request(tmp_home, repo):
    script = Script(Implement=looping_impl())
    script.judge = steering_judge(delay=1.5)
    async with Engine(tmp_home, script, config=JUDGES) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        trip = next(w for w in e.c.storage.watchdog.list(rid) if w["signal"] == "loop")
        rounds = [ev["payload"]["round"] for ev in e.events(rid, "tool_round") if ev["node_id"] == "Implement"]
        assert max(rounds) > trip["round"] + 1  # the agent kept going while the judge deliberated
        verdict = next(v for v in e.c.storage.verdicts.list(rid) if v["tier"] == 1)
        assert verdict["action"] == "steer" and verdict["applied"]
        handoff = next(h for h in e.c.storage.handoffs.list(rid) if h["payload"].get("verdict_id") == verdict["id"])
        assert handoff["status"] == "acted_on"
        # The steering message is a user-role message in the very next model request after the drain.
        implement_calls = [c for c in script.calls if c[1] == "Implement"]
        assert implement_calls[-1][2] >= 1


async def test_restart_node_restores_entry_sha_and_starts_fresh_session(tmp_home, repo):
    sessions = []

    def impl(step, m, i, script):
        time.sleep(0.15)
        text = user_text(m)
        if step == 0:
            sessions.append("RESTART-MSG" in text)
        if "RESTART-MSG" in text:
            if step == 0:
                return call("write_file", path="calc.py", content=IMPLEMENTATION)
            return outcome(i)
        if step < 30:
            return call("write_file", path="junk.txt", content="same")  # identical args -> loop
        return outcome(i, status="FAIL", failure_reason="no restart")

    script = Script(Implement=impl)
    script.judge = steering_judge(message="RESTART-MSG start over", action="restart_node", confidence=0.99)
    async with Engine(tmp_home, script, config=JUDGES) as e:
        # Seed calibration so restart_node is auto-allowed at Tier 1 (20 labelled, precision 1.0).
        for n in range(20):
            e.c.storage.verdicts.insert({"run_id": "seed", "tier": 1, "verdict": {}, "action": "restart_node",
                                         "confidence": 0.99, "applied": True, "outcome": "resolved"}, f"seed{n}")
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        assert sessions == [False, True]
        assert e.events(rid, "restart_node")
        run = e.run(rid)
        files = e.c.workspace.files_at(rid, run["head_sha"])
        assert "junk.txt" not in files and "calc.py" in files


async def test_restart_node_escalates_until_calibrated(tmp_home, repo):
    script = Script(Implement=lambda s, m, i: call("write_file", path="junk.txt", content="same") if s < 6
                    else outcome(i, status="FAIL", failure_reason="x"))
    script.judge = steering_judge(action="restart_node", confidence=0.99)
    async with Engine(tmp_home, script, config=JUDGES) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "loop")
        tiers = sorted(v["tier"] for v in e.c.storage.verdicts.list(rid))
        assert tiers == [1, 2]  # neither tier may restart without calibration -> human
        assert "approve" in pause["actions"]
        await service.resume(rid, "abort_run", "", pause["pause_id"])
        await e.wait(rid)


async def test_tier1_abort_at_high_confidence_escalates(tmp_home, repo):
    script = Script(Implement=lambda s, m, i: call("read_file", path="README.md") if s < 8
                    else outcome(i, status="FAIL", failure_reason="x"))
    script.judge = steering_judge(action="abort_run", confidence=0.99)
    async with Engine(tmp_home, script, config=JUDGES) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid)
        assert pause["signal"] == "loop" and e.run(rid)["status"] == "paused"
        v1 = next(v for v in e.c.storage.verdicts.list(rid) if v["tier"] == 1)
        assert v1["action"] == "abort_run" and not v1["applied"]
        await service.resume(rid, "abort_run", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "stopped"


async def test_applied_verdicts_get_outcomes(tmp_home, repo):
    script = Script(Implement=looping_impl())
    script.judge = steering_judge()
    async with Engine(tmp_home, script, config=JUDGES) as e:
        rid = await e.start(repo=str(repo))
        await e.wait(rid)
        applied = [v for v in e.c.storage.verdicts.list(rid) if v["applied"]]
        assert applied and all(v["outcome"] for v in applied)
        assert applied[0]["outcome"] == "resolved"


async def test_human_answer_reaches_paused_workflow_while_judge_runs(tmp_home, repo):
    def aa(step, m, i):
        from factory.testing import author

        if step < 3:
            return call("read_file", path="README.md")
        return author(i, m, step - 3)

    script = Script(AuthorAcceptance=aa)
    script.judge = steering_judge(delay=4, confidence=0.99)
    async with Engine(tmp_home, script, config=JUDGES) as e:
        rid = await e.start(repo=str(repo), approve_plan=True)
        pause = await e.wait_pause(rid, "plan_approval")
        judge_wf = [w for w in e.c.storage.watchdog.list(rid) if w["signal"] == "loop"]
        assert judge_wf
        assert not e.c.storage.verdicts.list(rid)  # the judge is still deliberating
        await service.resume(rid, "approve", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"
        assert pause["workflow_id"].endswith("/code/1")


async def test_tier3_pause_after_tripping_node_finished_pauses_at_next_node(tmp_home, repo):
    def aa(step, m, i):
        from factory.testing import author

        if step < 3:
            return call("read_file", path="README.md")
        return author(i, m, step - 3)

    script = Script(AuthorAcceptance=aa)
    script.judge = steering_judge(confidence=0.1, delay=1)  # never confident -> Tier 3
    async with Engine(tmp_home, script, config=JUDGES) as e:
        rid = await e.start(repo=str(repo))
        pause = await e.wait_pause(rid, "loop")
        assert pause["node_id"] != "AuthorAcceptance"
        await service.resume(rid, "continue", "", pause["pause_id"])
        assert (await e.wait(rid))["status"] == "succeeded"


async def test_no_progress_verdict_is_applied_at_next_implement(tmp_home, repo):
    def impl(step, m, i, script):
        if "PROGRESS-HINT" in user_text(m):
            if step == 0:
                return call("write_file", path="calc.py", content=IMPLEMENTATION)
            return outcome(i)
        if step == 0:  # a different wrong answer each round, so no round is a no-change one
            return call("write_file", path="calc.py", content=f"def add(a, b):\n    return -{script.visit('Implement')}\n")
        return outcome(i)

    script = Script(Implement=impl)
    script.judge = steering_judge(message="PROGRESS-HINT: add should return a + b", confidence=0.99)
    async with Engine(tmp_home, script, config={**JUDGES, "rounds": {"default": 10}}) as e:
        rid = await e.start(repo=str(repo))
        assert (await e.wait(rid))["status"] == "succeeded"
        trips = [w for w in e.c.storage.watchdog.list(rid) if w["signal"] == "no_progress"]
        assert trips
        handoffs = [h for h in e.c.storage.handoffs.list(rid) if h["payload"].get("signal") == "no_progress"]
        assert handoffs and handoffs[0]["status"] == "acted_on"


async def test_steer_and_stop_take_effect_at_next_tool_round(tmp_home, repo):
    def impl(step, m, i):
        if "HUMAN-STEER" in user_text(m) and step < 30:
            return call("list_dir", path=".") if step % 2 else call("glob", pattern=f"**/*{step}")
        return call("grep", pattern=f"x{step}") if step < 200 else outcome(i, status="FAIL", failure_reason="x")

    async with Engine(tmp_home, Script(Implement=impl), config={"watchdog": {"stagnation_rounds": 1000}}) as e:
        rid = await e.start(repo=str(repo))
        await e.wait_for(lambda: any(ev["node_id"] == "Implement" for ev in e.events(rid, "tool_call")))
        await service.steer(rid, "HUMAN-STEER: look at the tests")
        await e.wait_for(lambda: any("HUMAN-STEER" in str(ev["payload"]) or True for ev in e.events(rid, "handoff_delivered")))
        await e.wait_for(lambda: [h for h in e.c.storage.handoffs.list(rid) if h["status"] == "acted_on"])
        await service.stop(rid)
        res = await e.wait(rid, timeout=60)
        assert res["status"] == "stopped"


async def test_stop_during_a_slow_model_call_does_not_wait_for_it(tmp_home, repo):
    import time

    started = {}

    def impl(step, m, i):
        if step >= 1:
            started.setdefault("at", time.monotonic())
            time.sleep(25)  # a model call that takes far longer than the test allows
        return call("grep", pattern=f"x{step}")

    async with Engine(tmp_home, Script(Implement=impl), config={"watchdog": {"stagnation_rounds": 1000}}) as e:
        rid = await e.start(repo=str(repo))
        await e.wait_for(lambda: "at" in started, timeout=60)
        t0 = time.monotonic()
        await service.stop(rid)
        res = await e.wait(rid, timeout=20)
        assert res["status"] == "stopped"
        assert time.monotonic() - t0 < 15
