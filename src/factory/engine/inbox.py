"""The inbox: one topic, typed and correlated messages (spec Section 5.5)."""

from __future__ import annotations

from typing import Any

from dbos import DBOS

from factory.engine.runtime import blocking, c

TOPIC = "inbox"
RECV_TIMEOUT_S = 3600  # bounds each recv only


def message(kind: str, state: str, *, pause_id: str | None = None, sha: str | None = None,
            build: str | None = None, wait: str | None = None, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"kind": kind, "pause_id": pause_id, "sha": sha, "build": build, "wait": wait, "state": state,
            "payload": payload or {}}


def idempotency_key(msg: dict[str, Any]) -> str:
    kind = msg["kind"]
    if kind == "human_answer":
        return f"human_answer:{msg['pause_id']}"
    if kind == "ci_result":
        wait = f"{msg['wait']}:" if msg.get("wait") else ""
        return f"ci_result:{wait}{msg['sha']}:{msg['build']}:{msg['state']}"
    if kind == "pr_state":
        return f"pr_state:{msg['payload'].get('pr')}:{msg['state']}"
    return f"control:{msg['payload'].get('request_id') or msg['state']}"


def _matches(msg: dict[str, Any], expect: str, corr: dict[str, Any]) -> bool:
    if msg.get("kind") != expect:
        return False
    for key, value in corr.items():
        if value is None:
            continue
        if key in ("pause_id", "sha", "build"):
            if str(msg.get(key)) != str(value):
                return False
        elif key == "states" and msg.get("state") not in value:
            return False
    return True


@DBOS.step()
async def record_discarded(run_id: str, msg: dict[str, Any]) -> None:
    key = f"discarded:{DBOS.workflow_id}:{DBOS.step_id}"
    await blocking(c().storage.events.append, run_id, None, "inbox_discarded", {"message": msg}, key)


@DBOS.step()
async def clock() -> float:
    import time

    return time.time()


async def wait_inbox(run_id: str, expect: str, deadline: float | None = None, **correlation: Any) -> dict[str, Any]:
    """Called only by the paused workflow. Control messages always win; stale ones are discarded.
    With a deadline (epoch seconds, from a recorded clock step), returns {"kind": "timeout"} when it passes."""
    while True:
        timeout = RECV_TIMEOUT_S
        if deadline is not None:
            remaining = deadline - await clock()
            if remaining <= 0:
                return {"kind": "timeout", "state": "timeout", "payload": {}}
            timeout = min(timeout, max(1, int(remaining) + 1))
        msg = await DBOS.recv_async(TOPIC, timeout_seconds=timeout)
        if msg is None:
            continue
        if msg.get("kind") == "control":
            return msg
        if _matches(msg, expect, correlation):
            return msg
        await record_discarded(run_id, msg)


async def send(workflow_id: str, msg: dict[str, Any]) -> None:
    await DBOS.send_async(workflow_id, msg, TOPIC, idempotency_key=idempotency_key(msg))
