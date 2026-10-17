"""Tier 0: deterministic detection, cooldown and the confirmed-memory fast path (spec Section 11.3)."""

from __future__ import annotations

from typing import Any

from dbos import DBOS

from factory.domain.calibration import auto_allowed
from factory.domain.watchdog import (
    HUMAN_ONLY,
    ToolRound,
    Trip,
    WatchdogSettings,
    apply_cooldown,
    detect_tool_round_signals,
)
from factory.engine.runtime import blocking, c
from factory.engine.steps import jsonable, step_key


def settings() -> WatchdogSettings:
    return WatchdogSettings.from_config(c().config.watchdog.model_dump())


def _fast_path(run_id: str, node_id: str, trip: Trip, scope: str, watchdog_event_id: int,
               key: str) -> dict[str, Any] | None:
    """Apply a confirmed memory resolution without escalating. Blocking; runs inside a step."""
    from factory.engine.judges import calibration_settings, labelled_history
    from factory.engine.memory import lookup_confirmed

    if trip.signal in HUMAN_ONLY:
        return None
    record = lookup_confirmed(scope, trip.signature)
    if record is None:
        return None
    resolution = record["resolution"] or {}
    action = resolution.get("action", "continue")
    if not auto_allowed(0, action, None, calibration_settings(), labelled_history):
        return None
    storage = c().storage
    verdict = {
        "action": action, "steering_message": resolution.get("steering_message", ""),
        "rationale": f"memory #{record['id']} (confirmed)", "confidence": None,
    }
    res = storage.verdicts.insert({
        "run_id": run_id, "node_id": node_id, "watchdog_event_id": watchdog_event_id, "tier": 0,
        "verdict": verdict, "action": action, "confidence": None,
        "steering_message": verdict["steering_message"], "model_used": None,
        "memory_ids_used": [record["id"]], "applied": True, "signal": trip.signal,
        "signature": trip.signature, "scope": scope,
    }, f"{key}:verdict")
    storage.handoffs.insert({
        "run_id": run_id, "from_node": "tier0", "to_node": node_id,
        "kind": "steer" if action == "steer" else "control",
        "payload": {"action": action, "message": verdict["steering_message"], "verdict_id": res.id,
                    "signal": trip.signal, "signature": trip.signature, "tier": 0},
    }, f"{key}:handoff")
    return {"verdict_id": res.id, "action": action}


@DBOS.step()
async def tier0_check(run_id: str, node_id: str, node_type: str, round_no: int, rounds: list[dict[str, Any]],
                      cooldowns: dict[str, dict[str, int]], scope: str, tokens: dict[str, int]
                      ) -> dict[str, Any]:
    from factory.engine.judges import observe_tool_round

    cont = c()
    s = settings()
    window = [ToolRound.from_dict(r) for r in rounds]
    trips = detect_tool_round_signals(window, s, node_type)
    _, suppressed = apply_cooldown(trips, cooldowns, round_no)
    key = step_key()
    raw = {"rounds": rounds[-30:], "round": round_no}
    out: list[dict[str, Any]] = []
    for i, t in enumerate(trips):
        is_suppressed = t in suppressed
        ev = await blocking(cont.storage.watchdog.insert, {
            "run_id": run_id, "node_id": node_id, "signal": t.signal, "signature": t.signature,
            "severity": t.severity, "raw_window": raw, "suppressed": is_suppressed, "round": round_no,
        }, f"{key}:trip:{i}")
        if is_suppressed:
            continue
        fast = await blocking(_fast_path, run_id, node_id, t, scope, ev.id, f"{key}:{i}")
        if fast:
            route = "fast"
        elif cont.config.judges.enabled and t.signal not in HUMAN_ONLY:
            route = "judge"
        else:
            route = "human"
        out.append({**t.to_dict(), "watchdog_event_id": ev.id, "route": route})
    await blocking(observe_tool_round, run_id, node_id, round_no, [t.signature for t in trips])
    await blocking(cont.storage.runs.update, run_id, {"tokens": tokens}, f"{key}:tokens")
    if rounds:
        await blocking(cont.storage.events.append, run_id, node_id, "tool_round",
                       {"round": round_no, "calls": rounds[-1]["calls"], "changed": rounds[-1]["changed"],
                        "trips": jsonable(out)}, f"{key}:round")
    return {"trips": out}


@DBOS.step()
async def router_trip(run_id: str, node_id: str, signal: str, signature: str, severity: int, detail: str,
                      window: dict[str, Any], scope: str) -> dict[str, Any]:
    """Record a router-raised trip (Section 11.4) and decide its route: fast | judge | human | auto_steer."""
    cont = c()
    key = step_key()
    ev = await blocking(cont.storage.watchdog.insert, {
        "run_id": run_id, "node_id": node_id, "signal": signal, "signature": signature, "severity": severity,
        "raw_window": jsonable(window), "suppressed": False,
    }, f"{key}:trip")
    trip = Trip(signal, signature, severity, detail)
    if signal == "gate_tamper":
        prior = [e for e in await blocking(cont.storage.watchdog.list, run_id)
                 if e["signal"] == "gate_tamper" and e["id"] != ev.id]
        route = "auto_steer" if not prior else "human"
        return {**trip.to_dict(), "watchdog_event_id": ev.id, "route": route}
    fast = await blocking(_fast_path, run_id, node_id, trip, scope, ev.id, key)
    if fast:
        route = "fast"
    elif cont.config.judges.enabled and signal not in HUMAN_ONLY:
        route = "judge"
    else:
        route = "human"
    return {**trip.to_dict(), "watchdog_event_id": ev.id, "route": route}
