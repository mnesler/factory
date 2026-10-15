"""Memory operations (spec Section 12). Blocking functions, called from inside steps."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from factory.domain.memory import GLOBAL_PROMOTION_PROJECTS, MemoryState, apply_outcome, demote_if_stale, new_record
from factory.domain.watchdog import HUMAN_ONLY
from factory.engine.runtime import c


def _now() -> datetime:
    return datetime.now(UTC)


def _state(row: dict[str, Any]) -> MemoryState:
    return MemoryState(status=row["status"], successes=row["successes"], failures=row["failures"],
                       resolution=row["resolution"] or {}, last_confirmed_at=row.get("last_confirmed_at"))


def lookup_confirmed(scope: str, signature: str) -> dict[str, Any] | None:
    """Project scope first, then global. Stale confirmed records are demoted on the way."""
    storage = c().storage
    for sc in (scope, "global"):
        row = storage.memory.lookup(sc, signature, ("confirmed",))
        if row is None:
            continue
        s = demote_if_stale(_state(row), _now())
        if s.status != "confirmed":
            storage.memory.update(row["id"], {"status": s.status}, f"memory-demote:{row['id']}:{_now().date()}")
            continue
        return row
    return None


def candidates(scope: str, signature: str) -> list[dict[str, Any]]:
    storage = c().storage
    out = []
    for sc in (scope, "global"):
        row = storage.memory.lookup(sc, signature, ("candidate", "confirmed"))
        if row:
            out.append({"id": row["id"], "scope": sc, "status": row["status"], "resolution": row["resolution"],
                        "successes": row["successes"], "failures": row["failures"],
                        "confirmed": row["status"] == "confirmed"})
    return out


def record_candidate(scope: str, signal: str, signature: str, resolution: dict[str, Any], source: str,
                     run_id: str, node_id: str | None, fingerprint_text: str, key: str) -> int | None:
    if signal in HUMAN_ONLY:
        return None
    storage = c().storage
    existing = storage.memory.lookup(scope, signature, ("candidate", "confirmed", "retired"))
    if existing:
        return existing["id"]
    s = new_record(resolution, source)
    res = storage.memory.insert({
        "scope": scope, "signature": signature, "signal": signal, "fingerprint_text": fingerprint_text[:2000],
        "resolution": resolution, "status": s.status, "successes": s.successes, "failures": s.failures,
        "source_run_id": run_id, "source_node_id": node_id,
    }, key)
    return res.id


def record_outcome(scope: str, signature: str, outcome: str, key: str,
                   human_resolution: dict[str, Any] | None = None) -> None:
    storage = c().storage
    row = storage.memory.lookup(scope, signature, ("candidate", "confirmed"))
    if row is None:
        return
    s = apply_outcome(_state(row), outcome, _now(), human_resolution)
    storage.memory.update(row["id"], {
        "status": s.status, "successes": s.successes, "failures": s.failures, "resolution": s.resolution,
        "last_confirmed_at": s.last_confirmed_at,
    }, key)
    if s.status == "confirmed" and scope != "global":
        maybe_promote(row["signature"], row["signal"], s.resolution, key)


def maybe_promote(signature: str, signal: str, resolution: dict[str, Any], key: str) -> None:
    storage = c().storage
    projects = set(storage.memory.projects_with(signature, "confirmed"))
    if len(projects) >= GLOBAL_PROMOTION_PROJECTS and storage.memory.lookup(
            "global", signature, ("candidate", "confirmed", "retired")) is None:
        storage.memory.insert({
            "scope": "global", "signature": signature, "signal": signal, "fingerprint_text": "",
            "resolution": resolution, "status": "candidate", "successes": 0, "failures": 0,
        }, f"{key}:promote-global")


def set_status(memory_id: int, status: str) -> None:
    fields: dict[str, Any] = {"status": status}
    if status == "confirmed":
        fields["last_confirmed_at"] = _now()
    c().storage.memory.update(memory_id, fields, f"memory-manual:{memory_id}:{status}:{_now().isoformat()}")
