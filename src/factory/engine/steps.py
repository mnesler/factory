"""Common DBOS steps used by the router and the codergen workflow."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from dbos import DBOS

from factory.domain.watchdog import HUMAN_ONLY, JUDGED, allowed_actions
from factory.engine.runtime import blocking, c
from factory.ports.coder import AGENT_PORT
from factory.ports.notifier import Notification
from factory.ports.sandbox import SandboxSpec
from factory.telemetry import PAUSES, RUN_DURATION, RUN_TOKENS, RUNS_FINISHED, TRIPS

log = logging.getLogger("factory.steps")


def now() -> datetime:
    return datetime.now(UTC)


def step_key(suffix: str = "") -> str:
    return f"{DBOS.workflow_id}:{DBOS.step_id}{(':' + suffix) if suffix else ''}"


def jsonable(v: Any) -> Any:
    return json.loads(json.dumps(v, default=str))


# ---------------------------------------------------------------- run rows


@DBOS.step()
async def load_run(run_id: str) -> dict[str, Any]:
    row = await blocking(c().storage.runs.get, run_id)
    if row is None:
        raise RuntimeError(f"run {run_id!r} does not exist")
    return jsonable(row)


@DBOS.step()
async def set_run(run_id: str, fields: dict[str, Any]) -> None:
    await blocking(c().storage.runs.update, run_id, fields, step_key())


@DBOS.step()
async def record_event(run_id: str, node_id: str | None, kind: str, payload: dict[str, Any]) -> None:
    await blocking(c().storage.events.append, run_id, node_id, kind, jsonable(payload), step_key())


def sandbox_spec(run: dict[str, Any]) -> SandboxSpec:
    cont = c()
    paths = cont.workspace.paths(run["id"])
    opts = run.get("options") or {}
    return SandboxSpec(run_id=run["id"], work_dir=paths.work,
                       image=opts.get("image") or cont.config.sandbox.image,
                       network=opts.get("network") or cont.config.sandbox.network,
                       publish=(AGENT_PORT,) if (opts.get("coder") or cont.config.coder.engine) != "factory" else ())


def sandbox_for(run: dict[str, Any]):
    return c().sandbox((run.get("options") or {}).get("sandbox") or c().config.sandbox.backend)


# ---------------------------------------------------------------- handoffs


@DBOS.step()
async def drain_handoffs(run_id: str) -> list[dict[str, Any]]:
    return jsonable(await blocking(c().storage.handoffs.claim_pending, run_id))


@DBOS.step()
async def mark_acted(run_id: str, ids: list[int]) -> None:
    await blocking(c().storage.handoffs.mark_acted, ids, step_key())


@DBOS.step()
async def deliver_handoff(run_id: str, from_node: str | None, to_node: str | None, kind: str,
                          payload: dict[str, Any]) -> int:
    res = await blocking(c().storage.handoffs.insert, {
        "run_id": run_id, "from_node": from_node, "to_node": to_node, "kind": kind,
        "payload": jsonable(payload),
    }, step_key())
    return res.id


# ---------------------------------------------------------------- escalation and pauses


def is_judged(signal: str) -> bool:
    return signal in JUDGED and signal not in HUMAN_ONLY


@DBOS.step()
async def record_trip(run_id: str, node_id: str | None, signal: str, signature: str, severity: int,
                      window: dict[str, Any], suppressed: bool = False, round_no: int | None = None) -> int:
    TRIPS.add(1, {"signal": signal, "node": node_id or "", "suppressed": suppressed})
    res = await blocking(c().storage.watchdog.insert, {
        "run_id": run_id, "node_id": node_id, "signal": signal, "signature": signature,
        "severity": severity, "raw_window": jsonable(window), "suppressed": suppressed, "round": round_no,
    }, step_key())
    return res.id


@DBOS.step()
async def open_pause(run_id: str, pause: dict[str, Any]) -> None:
    """Record the run's current open pause and notify (Tier 3)."""
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    await blocking(cont.storage.runs.update, run_id, {"pause": jsonable(pause), "status": "paused"}, step_key())
    if pause.get("kind") == "human":
        signal = pause.get("signal") or "pause"
        PAUSES.add(1, {"signal": signal, "node": pause.get("node_id") or ""})
        body = pause.get("summary") or f"{signal} at {pause.get('node_id')}"
        n = Notification(
            kind="escalation", run_id=run_id, title=f"Factory needs you: {signal}",
            body=f"{(run or {}).get('goal', '')[:120]}\n{body}", url=cont.config.run_url(run_id), signal=signal,
            actions=pause.get("actions", []),
            extra={"pause_id": pause["pause_id"], "node_id": pause.get("node_id"),
                   "forge": (run or {}).get("mode") == "forge", "verdicts": pause.get("verdicts", []),
                   "signature": pause.get("signature")},
        )
        await blocking(cont.notifier.notify, n)


@DBOS.step()
async def close_pause(run_id: str, pause_id: str, answer: dict[str, Any]) -> None:
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run and (run.get("pause") or {}).get("pause_id") == pause_id:
        await blocking(cont.storage.runs.update, run_id, {"pause": None, "status": "running"}, step_key())
    if run and run["mode"] == "forge":
        from factory.engine.forge_projection import on_resume

        try:
            await blocking(on_resume, run_id)
        except Exception as exc:
            log.warning("could not clear needs-human-review for %s: %s", run_id, exc)
    await blocking(cont.storage.events.append, run_id, (run or {}).get("current_node"), "pause_answered",
                   {"pause_id": pause_id, "answer": jsonable(answer)}, step_key("answered"))


@DBOS.step()
async def set_waiting(run_id: str, waiting: dict[str, Any] | None, status: str | None = None) -> None:
    fields: dict[str, Any] = {"pause": jsonable(waiting)}
    if status:
        fields["status"] = status
    await blocking(c().storage.runs.update, run_id, fields, step_key())


class PauseCounter:
    """Deterministic pause sequence within one workflow execution."""

    def __init__(self, start: int = 0):
        self.n = start

    def next(self) -> int:
        self.n += 1
        return self.n


async def human_pause(run_id: str, node_id: str | None, signal: str, counter: PauseCounter, *,
                      summary: str = "", signature: str | None = None, watchdog_event_id: int | None = None,
                      verdicts: list[dict[str, Any]] | None = None, extra: dict[str, Any] | None = None
                      ) -> dict[str, Any]:
    """Pause this workflow until a human answers. Returns {"action", "message", "control"}."""
    from factory.engine.inbox import wait_inbox
    from factory.engine.judges import record_human_answer

    pause_id = f"{DBOS.workflow_id}:{counter.next()}"
    has_tier2 = any(v.get("tier") == 2 for v in (verdicts or []))
    pause = {
        "kind": "human", "pause_id": pause_id, "workflow_id": DBOS.workflow_id, "node_id": node_id,
        "signal": signal, "signature": signature, "summary": summary,
        "actions": allowed_actions(signal, has_tier2), "watchdog_event_id": watchdog_event_id,
        "verdicts": verdicts or [], **(extra or {}),
    }
    await open_pause(run_id, pause)
    msg = await wait_inbox(run_id, "human_answer", pause_id=pause_id)
    if msg.get("kind") == "control":
        answer = {"action": "abort_run", "message": msg.get("payload", {}).get("message", "stopped"),
                  "control": True}
    else:
        payload = msg.get("payload") or {}
        answer = {"action": msg.get("state"), "message": payload.get("message", ""),
                  "user": payload.get("user", ""), "control": False}
        if answer["action"] == "approve":
            suggested = next((v for v in reversed(verdicts or []) if v.get("tier") == 2), None)
            if suggested:
                answer = {**answer, "action": suggested.get("action", "continue"),
                          "message": answer["message"] or suggested.get("steering_message", ""),
                          "approved": True}
            else:
                answer["action"] = "continue" if signal != "plan_approval" else "approve"
    await close_pause(run_id, pause_id, answer)
    if not answer.get("control") and signal not in ("plan_approval", "wait_human"):
        await record_human_answer(run_id, node_id, signal, signature, watchdog_event_id, answer)
    return answer


# ---------------------------------------------------------------- completion


@DBOS.step()
async def finalize_run(run_id: str, status: str, reason: str = "", head_sha: str | None = None) -> None:
    from factory.engine.judges import label_inconclusive

    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    fields: dict[str, Any] = {"status": status, "finished_at": now(), "pause": None,
                              "error": reason or None}
    if head_sha:
        fields["head_sha"] = head_sha
    await blocking(cont.storage.runs.update, run_id, fields, step_key("run"))
    await blocking(cont.storage.handoffs.expire_pending, run_id, step_key("expire"))
    if run:
        attrs = {"status": status, "mode": run.get("mode") or "", "graph": run.get("graph_name") or ""}
        RUNS_FINISHED.add(1, attrs)
        created = run.get("created_at")
        if isinstance(created, datetime) and created.tzinfo:
            RUN_DURATION.record((fields["finished_at"] - created).total_seconds(), attrs)
        tokens = run.get("tokens") or {}
        RUN_TOKENS.record((tokens.get("input") or 0) + (tokens.get("output") or 0), attrs)
    await blocking(label_inconclusive, run_id)
    try:
        if run:
            sandbox_for(jsonable(run)).teardown(run_id)
    except Exception as exc:
        log.warning("sandbox teardown for %s failed: %s", run_id, exc)
    goal = (run or {}).get("goal", "")[:120]
    await blocking(cont.notifier.notify, Notification(
        kind="run_complete", run_id=run_id, title=f"Factory run {status}", body=f"{goal}\n{reason}".strip(),
        url=cont.config.run_url(run_id)))
