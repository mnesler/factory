"""Tier 0 deterministic detectors (spec Section 11.3). Pure functions over a recorded window."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from factory.domain.normalize import normalize_finding, short_hash

WINDOW_ROUNDS = 30

# Signals whose only route is Tier 3. Tiers 1-2 never see them and memory never resolves them.
HUMAN_ONLY = frozenset({
    "provider_credit", "provider_unavailable", "baseline_red", "checkred", "plan_criteria", "round_cap",
    "ci_infra", "external_push", "lock_conflict", "exit_check", "needs_migration", "model_output",
    "no_change", "stage_fail", "test_repair", "verify_env",
})
JUDGED = frozenset({"loop", "error_cascade", "stagnation", "no_progress", "review_repeat", "ci_repeat"})

# Allowed human actions per signal (Section 11.6). `approve` is added when a Tier 2 verdict exists.
ALL_ACTIONS = ("continue", "steer", "restart_node", "abort_run")
SIGNAL_ACTIONS: dict[str, tuple[str, ...]] = {
    "gate_tamper": ALL_ACTIONS,
    "round_cap": ALL_ACTIONS,
    "checkred": ("continue", "steer", "abort_run"),
    "plan_criteria": ("continue", "steer", "abort_run"),
    "baseline_red": ("continue", "steer", "abort_run"),
    "provider_credit": ("continue", "abort_run"),
    "provider_unavailable": ("continue", "abort_run"),
    "model_output": ("continue", "steer", "abort_run"),
    "stage_fail": ("continue", "steer", "abort_run"),
    "test_repair": ("continue", "steer", "abort_run"),
    "ci_infra": ("continue", "abort_run"),
    "verify_env": ("continue", "steer", "abort_run"),
    "external_push": ("continue", "restart_node", "abort_run"),
    "lock_conflict": ("continue", "abort_run"),
    "exit_check": ("continue", "abort_run"),
    "needs_migration": ("continue", "abort_run"),
    "plan_approval": ("approve", "steer", "abort_run"),
}


def allowed_actions(signal: str, has_tier2: bool = False) -> list[str]:
    actions = list(SIGNAL_ACTIONS.get(signal, ALL_ACTIONS))
    if has_tier2 and signal not in HUMAN_ONLY and "approve" not in actions:
        actions.insert(0, "approve")
    return actions


@dataclass
class ToolCall:
    tool: str
    args_hash: str
    paths: list[str] = field(default_factory=list)
    error_fp: str | None = None
    mutating: bool = False


@dataclass
class ToolRound:
    index: int
    calls: list[ToolCall]
    changed: bool  # the workspace snapshot moved during this round

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> ToolRound:
        return cls(d["index"], [ToolCall(**c) for c in d["calls"]], d["changed"])


@dataclass
class Trip:
    signal: str
    signature: str
    severity: int = 1
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class WatchdogSettings:
    loop_repeats: int = 3
    error_count: int = 3
    error_of_last: int = 10
    stagnation_rounds: int = 20
    no_progress_verifies: int = 3
    cooldown_rounds: int = 10

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any]) -> WatchdogSettings:
        ec = cfg.get("error_cascade", {}) or {}
        return cls(
            loop_repeats=cfg.get("loop_repeats", 3),
            error_count=ec.get("count", 3),
            error_of_last=ec.get("of_last", 10),
            stagnation_rounds=cfg.get("stagnation_rounds", 20),
            no_progress_verifies=cfg.get("no_progress_verifies", 3),
            cooldown_rounds=cfg.get("cooldown_rounds", 10),
        )


def detect_loop(rounds: Sequence[ToolRound], s: WatchdogSettings) -> Trip | None:
    seq = [(c.tool, c.args_hash) for r in rounds for c in r.calls]
    n = s.loop_repeats
    for k in (1, 2, 3):
        if len(seq) < k * n:
            continue
        tail = seq[-k * n:]
        pattern = tail[:k]
        if k > 1 and len(set(pattern)) < k:
            continue  # a shorter cycle; reported at its own length
        if all(tail[i] == pattern[i % k] for i in range(len(tail))):
            tools = "+".join(t for t, _ in pattern)
            sig = f"loop:{tools}:{short_hash('|'.join(h for _, h in pattern))}"
            return Trip("loop", sig, severity=_repeat_count(seq, pattern) // n, detail=f"cycle of {k} x{n}")
    return None


def _repeat_count(seq: list[tuple[str, str]], pattern: list[tuple[str, str]]) -> int:
    k, count, i = len(pattern), 0, len(seq)
    while i - k >= 0 and seq[i - k:i] == pattern:
        count += 1
        i -= k
    return count


def detect_error_cascade(rounds: Sequence[ToolRound], s: WatchdogSettings) -> Trip | None:
    results = [c for r in rounds for c in r.calls][-s.error_of_last:]
    counts: dict[str, int] = {}
    for c in results:
        if c.error_fp:
            counts[c.error_fp] = counts.get(c.error_fp, 0) + 1
    hits = [(n, fp) for fp, n in counts.items() if n >= s.error_count]
    if not hits:
        return None
    n, fp = max(hits)
    return Trip("error_cascade", f"error:{short_hash(fp)}", severity=n // s.error_count, detail=fp)


def detect_stagnation(rounds: Sequence[ToolRound], s: WatchdogSettings, node_type: str) -> Trip | None:
    if len(rounds) < s.stagnation_rounds:
        return None
    seen: set[str] = set()
    stale = 0
    for r in rounds:
        new_path = False
        for c in r.calls:
            for p in c.paths:
                if p not in seen:
                    seen.add(p)
                    new_path = True
        if r.changed or new_path:
            stale = 0
        else:
            stale += 1
    if stale >= s.stagnation_rounds:
        return Trip("stagnation", f"stagnation:{node_type}", severity=stale // s.stagnation_rounds)
    return None


def detect_tool_round_signals(rounds: Sequence[ToolRound], s: WatchdogSettings, node_type: str) -> list[Trip]:
    window = list(rounds)[-WINDOW_ROUNDS:]
    trips = []
    for t in (detect_loop(window, s), detect_error_cascade(window, s),
              detect_stagnation(list(rounds), s, node_type)):
        if t:
            trips.append(t)
    return trips


def detect_no_progress(failing_counts: Sequence[int], failing_ids: Sequence[str],
                       s: WatchdogSettings) -> Trip | None:
    """`failing_counts` is the history of verify.failing_count, oldest first, for failing Verifies."""
    n = s.no_progress_verifies
    if len(failing_counts) < n:
        return None
    window = list(failing_counts)[-n:]
    if all(c >= window[0] for c in window[1:]) and window[-1] > 0:
        return Trip("no_progress", f"no_progress:{short_hash(','.join(sorted(failing_ids)))}")
    return None


def findings_signature(findings: Iterable[Mapping[str, Any]]) -> str:
    keys = sorted(
        normalize_finding(f.get("message", ""), f.get("path"), f.get("criterion"))
        for f in findings if f.get("severity") == "blocking"
    )
    return short_hash("\n".join(keys))


def detect_review_repeat(history: Sequence[str]) -> Trip | None:
    """`history` holds the findings signature of each request_changes Review, oldest first."""
    if len(history) >= 2 and history[-1] == history[-2]:
        return Trip("review_repeat", f"review:{history[-1]}")
    return None


def detect_ci_repeat(history: Sequence[str]) -> Trip | None:
    if len(history) >= 2 and history[-1] == history[-2]:
        return Trip("ci_repeat", f"ci:{history[-1]}")
    return None


@dataclass
class Cooldown:
    until_round: int
    severity: int


def apply_cooldown(trips: list[Trip], cooldowns: Mapping[str, Mapping[str, int]],
                   round_no: int) -> tuple[list[Trip], list[Trip]]:
    """Split trips into (active, suppressed). Suppressed trips are still recorded for labelling."""
    active, suppressed = [], []
    for t in trips:
        cd = cooldowns.get(t.signature)
        if cd and cd.get("inflight"):
            suppressed.append(t)  # a judge for this signature is still deliberating
        elif cd and round_no < cd["until_round"] and t.severity <= cd["severity"]:
            suppressed.append(t)
        else:
            active.append(t)
    return active, suppressed
