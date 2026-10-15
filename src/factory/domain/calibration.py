"""Calibration and the auto-action policy (spec Section 11.7)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass

CALIBRATED_ACTIONS = frozenset({"restart_node"})


@dataclass(frozen=True)
class CalibrationSettings:
    threshold_tier1: float = 0.85
    threshold_tier2: float = 0.70
    min_verdicts: int = 20
    target_precision: float = 0.8

    def threshold(self, tier: int) -> float:
        return {1: self.threshold_tier1, 2: self.threshold_tier2}.get(tier, 1.0)


@dataclass(frozen=True)
class LabelledVerdict:
    tier: int
    action: str
    confidence: float
    outcome: str  # resolved | recurred | overridden | inconclusive


def precision(verdicts: Iterable[LabelledVerdict]) -> tuple[int, float | None]:
    counted = [v for v in verdicts if v.outcome in ("resolved", "recurred", "overridden")]
    if not counted:
        return 0, None
    good = sum(1 for v in counted if v.outcome == "resolved")
    return len(counted), good / len(counted)


def is_calibrated(verdicts: Iterable[LabelledVerdict], tier: int, action: str,
                  s: CalibrationSettings) -> bool:
    threshold = s.threshold(tier)
    relevant = [v for v in verdicts if v.tier == tier and v.action == action and v.confidence >= threshold]
    n, p = precision(relevant)
    return n >= s.min_verdicts and p is not None and p >= s.target_precision


def auto_allowed(tier: int, action: str, confidence: float | None, s: CalibrationSettings,
                 history: Callable[[], list[LabelledVerdict]]) -> bool:
    if action == "abort_run":
        if tier < 2:
            return False
        return (confidence or 0) >= s.threshold(2) and is_calibrated(history(), 2, "abort_run", s)
    if action in ("continue", "steer"):
        if tier == 0:
            return True  # allowed by the memory record's confirmation
        return confidence is not None and confidence >= s.threshold(tier)
    if action == "restart_node":
        record_tier = 2 if tier == 0 else tier
        if tier > 0 and (confidence is None or confidence < s.threshold(tier)):
            return False
        return is_calibrated(history(), record_tier, "restart_node", s)
    return False


@dataclass
class CalibrationRow:
    tier: int
    action: str
    count: int
    labelled: int
    precision: float | None
    threshold: float
    suggested_threshold: float | None


def report(verdicts: Iterable[LabelledVerdict], s: CalibrationSettings) -> list[CalibrationRow]:
    verdicts = list(verdicts)
    rows = []
    keys = sorted({(v.tier, v.action) for v in verdicts})
    for tier, action in keys:
        mine = [v for v in verdicts if v.tier == tier and v.action == action]
        threshold = s.threshold(tier)
        n, p = precision([v for v in mine if v.confidence >= threshold])
        rows.append(CalibrationRow(tier, action, len(mine), n, p, threshold,
                                   suggest_threshold(mine, s.target_precision)))
    return rows


def suggest_threshold(verdicts: list[LabelledVerdict], target: float) -> float | None:
    for t in sorted({v.confidence for v in verdicts}):
        n, p = precision([v for v in verdicts if v.confidence >= t])
        if n and p is not None and p >= target:
            return t
    return None


def thresholds_from_config(judges: Mapping[str, float], calibration: Mapping[str, float]) -> CalibrationSettings:
    return CalibrationSettings(
        threshold_tier1=float(judges.get("threshold_tier1", 0.85)),
        threshold_tier2=float(judges.get("threshold_tier2", 0.70)),
        min_verdicts=int(calibration.get("min_verdicts", 20)),
        target_precision=float(calibration.get("target_precision", 0.8)),
    )
