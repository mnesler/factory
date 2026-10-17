"""Feasibility spike: PydanticAI (DBOSDurability) + DBOS for Factory's codergen loop.

Questions (see README.md for results):
  Q1  Every model request inside agent.run() is its own DBOS step.
  Q2  Tool calls are their own DBOS steps (via explicit @DBOS.step inside the tool).
  Q3  A capability hook can run DBOS steps (Tier 0, drain_handoffs) *between* tool rounds,
      recorded at workflow level (not folded into the model step).
  Q4  A steering message injected there reaches the very next model request, and replays
      identically after a crash.
  Q5  kill -9 mid-tool-step: recovery re-executes only that step; no model call is repeated.
  Q6  An async judge workflow on an `aux` queue runs without blocking the agent, and its
      handoff is picked up at a later tool round.
  Q7  restart_node / abort_run can be raised from the hook and handled in the workflow,
      including a second agent.run() in the same workflow.
  Q8  Inbox pattern: typed, correlated messages on one topic; send idempotency keys dedupe.
  Q9  All of the above on DBOS's SQLite system database.

Usage:
  python spike.py agent RUN_ID [--handoff KIND:PAYLOAD]   start a codergen run and wait
  python spike.py recover RUN_ID                           launch (recovers) and wait for RUN_ID
  python spike.py inbox                                    inbox / send scenario
  python spike.py steps WF_ID                              print recorded steps
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dbos import DBOS, DBOSConfig, Queue, SetWorkflowID
from pydantic import BaseModel
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec.dbos import DBOSDurability
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, ToolCallPart, UserPromptPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.models.function import AgentInfo, FunctionModel

STATE = Path(os.environ.get("SPIKE_STATE", "state")).resolve()
WORK = STATE / "work"
STATE.mkdir(parents=True, exist_ok=True)
WORK.mkdir(exist_ok=True)


def log(event: str, **kw) -> None:
    with open(STATE / "log.jsonl", "a") as f:
        f.write(json.dumps({"pid": os.getpid(), "t": round(time.time(), 3), "event": event, **kw}) + "\n")


# ---------------------------------------------------------------- application store (handoffs)

def db() -> sqlite3.Connection:
    c = sqlite3.connect(STATE / "app.db", isolation_level=None, timeout=5)
    c.execute("pragma journal_mode=wal")
    c.execute(
        "create table if not exists handoffs(id integer primary key, run_id text, kind text,"
        " payload text, status text default 'pending', idem text unique)"
    )
    return c


def insert_handoff(run_id: str, kind: str, payload: dict, idem: str) -> bool:
    cur = db().execute(
        "insert or ignore into handoffs(run_id, kind, payload, idem) values (?,?,?,?)",
        (run_id, kind, json.dumps(payload), idem),
    )
    return cur.rowcount == 1


def claim_pending(run_id: str) -> list[dict]:
    c = db()
    c.execute("BEGIN IMMEDIATE")
    rows = c.execute(
        "select id, kind, payload from handoffs where run_id=? and status='pending' order by id", (run_id,)
    ).fetchall()
    c.executemany("update handoffs set status='delivered' where id=?", [(r[0],) for r in rows])
    c.execute("COMMIT")
    return [{"id": r[0], "kind": r[1], "payload": json.loads(r[2])} for r in rows]


# ---------------------------------------------------------------- steps

@DBOS.step()
async def tier0_check(run_id: str, round_no: int) -> bool:
    log("tier0", round=round_no, in_step=DBOS.step_status is not None)
    return round_no == 2  # deterministic "trip" on the second tool round


@DBOS.step()
async def drain_handoffs(run_id: str) -> list[dict]:
    got = claim_pending(run_id)
    log("drain", n=len(got), kinds=[h["kind"] for h in got])
    return got


@DBOS.step()
async def write_file_step(path: str, content: str) -> int:
    log("tool_write", path=path, content=content)
    (WORK / path).write_text(content)
    return len(content)


@DBOS.step()
async def shell_step(command: str) -> str:
    log("tool_shell_start", command=command)
    (STATE / "shell-started").touch()
    await asyncio.sleep(float(os.environ.get("SHELL_SLEEP", "1")))
    log("tool_shell_end")
    return "exit 0"


@DBOS.step()
async def judge_step(signal: str) -> str:
    log("judge_call", signal=signal)
    return "STEER: try writing b.txt"


@DBOS.step()
async def write_handoff_step(run_id: str, kind: str, payload: dict, idem: str) -> bool:
    inserted = insert_handoff(run_id, kind, payload, idem)
    log("handoff_written", kind=kind, inserted=inserted)
    return inserted


aux: Queue | None = None  # registered after launch (DBOS 3.x persists queues)


@DBOS.workflow()
async def judge_workflow(run_id: str, signal: str) -> None:
    msg = await judge_step(signal)
    await write_handoff_step(run_id, "steer", {"message": msg}, idem=f"{DBOS.workflow_id}:steer")


# ---------------------------------------------------------------- agent

class Outcome(BaseModel):
    status: Literal["SUCCESS", "PARTIAL_SUCCESS", "RETRY", "FAIL"]
    notes: str


@dataclass
class Deps:
    run_id: str
    round: int = 0


class RestartNode(Exception):
    pass


class AbortRun(Exception):
    pass


class Watchdog(AbstractCapability[Deps]):
    """Runs Tier 0 + drain_handoffs before every model request after the first (= between tool rounds)."""

    async def before_model_request(self, ctx: RunContext[Deps], request_context: ModelRequestContext):
        deps = ctx.deps
        deps.round += 1
        log("hook", round=deps.round, in_step=DBOS.step_status is not None, wf=DBOS.workflow_id)
        if deps.round == 1:
            return request_context
        if await tier0_check(deps.run_id, deps.round):
            # Async judge: enqueue and do not wait (Q6).
            with SetWorkflowID(f"{DBOS.workflow_id}:judge:{deps.round}"):
                await aux.enqueue_async(judge_workflow, deps.run_id, "stagnation")
        for h in await drain_handoffs(deps.run_id):
            if h["kind"] == "steer":
                text = h["payload"]["message"]
                # Persistent history change goes through ctx.messages (last request = tool returns).
                last = ctx.messages[-1]
                assert isinstance(last, ModelRequest)
                last.parts.append(UserPromptPart(content=text))
                if request_context.messages is not ctx.messages and request_context.messages[-1] is not last:
                    request_context.messages[-1].parts.append(UserPromptPart(content=text))
                log("steer_injected", text=text)
            elif h["kind"] == "control" and h["payload"]["action"] == "restart_node":
                raise RestartNode(h["payload"]["message"])
            elif h["kind"] == "control" and h["payload"]["action"] == "pause":
                # Human pause inside the agent node: the paused workflow itself waits on its inbox.
                pause_id = f"{DBOS.workflow_id}:{deps.round}"
                log("paused", pause_id=pause_id)
                while True:
                    msg = await DBOS.recv_async("inbox", timeout_seconds=1)
                    if msg and msg.get("pause_id") == pause_id:
                        break
                log("resumed", answer=msg["state"])
                if msg["state"] == "abort_run":
                    raise AbortRun("human")
            elif h["kind"] == "control" and h["payload"]["action"] == "abort_run":
                raise AbortRun(h["payload"].get("message", ""))
        return request_context


def script(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    n = sum(isinstance(m, ModelResponse) for m in messages)
    saw_steer = any(
        isinstance(p, UserPromptPart) and "STEER" in str(p.content)
        for m in messages
        if isinstance(m, ModelRequest)
        for p in m.parts
    )
    log("model_call", n=n, saw_steer=saw_steer)
    if n == 0:  # two tool calls in one response: order must be deterministic
        return ModelResponse(parts=[
            ToolCallPart("write_file", {"path": "a.txt", "content": "1"}),
            ToolCallPart("write_file", {"path": "a2.txt", "content": "2"}),
        ])
    if n == 1:
        return ModelResponse(parts=[ToolCallPart("shell", {"command": "make test"})])
    if n == 2:
        return ModelResponse(parts=[ToolCallPart("write_file", {
            "path": "b.txt", "content": "steered" if saw_steer else "unsteered"})])
    return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {
        "status": "SUCCESS", "notes": f"saw_steer={saw_steer}"})])


agent = Agent(
    FunctionModel(script),
    name="codergen",
    deps_type=Deps,
    output_type=Outcome,
    capabilities=[Watchdog(), DBOSDurability(parallel_execution_mode="sequential")],
)


@agent.tool
async def write_file(ctx: RunContext[Deps], path: str, content: str) -> int:
    return await write_file_step(path, content)


@agent.tool
async def shell(ctx: RunContext[Deps], command: str) -> str:
    return await shell_step(command)


@DBOS.workflow()
async def codergen_workflow(run_id: str, prompt: str) -> dict:
    restarts = 0
    while True:
        try:
            result = await agent.run(prompt, deps=Deps(run_id))
            return {"outcome": result.output.model_dump(), "restarts": restarts}
        except RestartNode as e:
            restarts += 1
            log("restart_node", message=str(e))
            prompt = f"{prompt}\n\nSTEER (restart): {e}"
        except AbortRun as e:
            log("abort_run", message=str(e))
            return {"outcome": {"status": "FAIL", "notes": f"aborted: {e}"}, "restarts": restarts}


# ---------------------------------------------------------------- inbox scenario (Q8)

@DBOS.workflow()
async def waiter_workflow() -> dict:
    out: dict = {"answers": {}, "discarded": []}
    for pause_id in ("p1", "p2"):
        for _ in range(20):
            msg = await DBOS.recv_async("inbox", timeout_seconds=1)
            if msg is None:
                continue
            if msg["kind"] == "human_answer" and msg["pause_id"] == pause_id:
                out["answers"][pause_id] = msg["state"]
                break
            out["discarded"].append(msg)
    return out


# ---------------------------------------------------------------- driver

def launch() -> None:
    config: DBOSConfig = {"name": "spike", "system_database_url": f"sqlite:///{STATE / 'dbos.sqlite'}"}
    if os.environ.get("APP_VERSION"):
        config["application_version"] = os.environ["APP_VERSION"]
    DBOS(config=config)
    DBOS.launch()
    global aux
    aux = DBOS.register_queue("aux", polling_interval_sec=0.1)


def print_steps(wf_id: str) -> None:
    for s in DBOS.list_workflow_steps(wf_id):
        print(f"  {s['function_id']:>3} {s['function_name']}")


def main() -> None:
    cmd = sys.argv[1]
    if cmd == "answer":
        # External sender: DBOSClient does NOT launch, so it never recovers (and races) workflows.
        from dbos import DBOSClient
        client = DBOSClient(system_database_url=f"sqlite:///{STATE / 'dbos.sqlite'}")
        client.send(sys.argv[2], {"kind": "human_answer", "pause_id": sys.argv[3], "state": sys.argv[4]},
                    "inbox", idempotency_key=f"human_answer:{sys.argv[3]}")
        return
    launch()
    if cmd == "agent":
        run_id = sys.argv[2]
        if "--handoff" in sys.argv:
            kind, action = sys.argv[sys.argv.index("--handoff") + 1].split(":")
            insert_handoff(run_id, kind, {"action": action, "message": f"human says {action}"}, f"pre:{action}")
        print(json.dumps(asyncio.run(_start(run_id))))
    elif cmd == "recover":
        wf = f"{sys.argv[2]}/implement/1"
        print(json.dumps(DBOS.retrieve_workflow(wf).get_result()))
    elif cmd == "steps":
        print_steps(sys.argv[2])
    elif cmd == "inbox":
        asyncio.run(_inbox())
    DBOS.destroy()


async def _start(run_id: str) -> dict:
    with SetWorkflowID(f"{run_id}/implement/1"):
        h = await DBOS.start_workflow_async(codergen_workflow, run_id, "implement the thing")
    return await h.get_result()


async def _inbox() -> None:
    with SetWorkflowID("waiter"):
        h = await DBOS.start_workflow_async(waiter_workflow)
    send = DBOS.send_async
    await send("waiter", {"kind": "human_answer", "pause_id": "p0", "state": "stale"}, "inbox", idempotency_key="a")
    await send("waiter", {"kind": "human_answer", "pause_id": "p1", "state": "continue"}, "inbox", idempotency_key="b")
    await send("waiter", {"kind": "human_answer", "pause_id": "p1", "state": "continue"}, "inbox", idempotency_key="b")  # same key: dedupe?
    await send("waiter", {"kind": "human_answer", "pause_id": "p1", "state": "steer-from-comment"}, "inbox", idempotency_key="c")  # 2nd answer, other channel
    await asyncio.sleep(1.5)
    await send("waiter", {"kind": "human_answer", "pause_id": "p2", "state": "abort_run"}, "inbox", idempotency_key="d")
    print(json.dumps(await h.get_result(), indent=1))


if __name__ == "__main__":
    main()
