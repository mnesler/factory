"""Memory lifecycle (spec Section 12). Pure functions over plain records."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

CONFIRM_SUCCESSES = 2
CONFIRM_SCORE = 0.75
RETIRE_MIN_OUTCOMES = 3
RETIRE_SCORE = 0.4
STALE_AFTER = timedelta(days=90)
GLOBAL_PROMOTION_PROJECTS = 3


def score(successes: int, failures: int) -> float:
    return (successes + 1) / (successes + failures + 2)


@dataclass
class MemoryState:
    status: str
    successes: int
    failures: int
    resolution: dict[str, Any]
    last_confirmed_at: datetime | None


def new_record(resolution: dict[str, Any], source: str) -> MemoryState:
    return MemoryState(
        status="candidate",
        successes=1 if source == "human" else 0,
        failures=0,
        resolution=resolution,
        last_confirmed_at=None,
    )


def apply_outcome(state: MemoryState, outcome: str, now: datetime,
                  human_resolution: dict[str, Any] | None = None) -> MemoryState:
    s = MemoryState(**state.__dict__)
    if outcome == "resolved":
        s.successes += 1
        s.last_confirmed_at = now
    elif outcome == "recurred":
        s.failures += 1
    elif outcome == "overridden":
        s.failures += 1
        if human_resolution:
            s.resolution = human_resolution
    else:
        return s
    return transition(s, now)


def transition(s: MemoryState, now: datetime) -> MemoryState:
    sc = score(s.successes, s.failures)
    if s.status == "candidate" and s.successes >= CONFIRM_SUCCESSES and sc >= CONFIRM_SCORE:
        s.status = "confirmed"
    if s.successes + s.failures >= RETIRE_MIN_OUTCOMES and sc < RETIRE_SCORE:
        s.status = "retired"
    return demote_if_stale(s, now)


def demote_if_stale(s: MemoryState, now: datetime) -> MemoryState:
    if s.status == "confirmed" and s.last_confirmed_at is not None and now - s.last_confirmed_at > STALE_AFTER:
        s.status = "candidate"
    return s
