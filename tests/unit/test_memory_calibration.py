from datetime import UTC, datetime, timedelta

from factory.domain.calibration import CalibrationSettings, LabelledVerdict, auto_allowed, report
from factory.domain.memory import apply_outcome, demote_if_stale, new_record, score

NOW = datetime(2026, 10, 1, tzinfo=UTC)


def test_candidate_to_confirmed_after_two_resolutions():
    s = new_record({"action": "steer"}, "judge")
    s = apply_outcome(s, "resolved", NOW)
    assert s.status == "candidate"
    s = apply_outcome(s, "resolved", NOW)
    assert s.status == "confirmed" and score(2, 0) == 0.75


def test_human_resolutions_start_with_one_success():
    s = new_record({"action": "steer"}, "human")
    assert s.successes == 1
    assert apply_outcome(s, "resolved", NOW).status == "confirmed"


def test_retire_below_point_four_after_three_outcomes():
    s = new_record({"action": "steer"}, "judge")
    for o in ("recurred", "recurred", "recurred"):
        s = apply_outcome(s, o, NOW)
    assert s.status == "retired"


def test_overridden_replaces_resolution_and_inconclusive_is_noop():
    s = new_record({"action": "steer", "steering_message": "a"}, "judge")
    s2 = apply_outcome(s, "inconclusive", NOW)
    assert (s2.successes, s2.failures) == (0, 0)
    s3 = apply_outcome(s, "overridden", NOW, {"action": "restart_node", "steering_message": "b"})
    assert s3.failures == 1 and s3.resolution["action"] == "restart_node"


def test_stale_confirmed_demoted():
    s = new_record({"action": "steer"}, "human")
    s = apply_outcome(s, "resolved", NOW - timedelta(days=200))
    assert s.status == "confirmed"
    assert demote_if_stale(s, NOW).status == "candidate"  # last confirmed more than 90 days ago
    fresh = apply_outcome(new_record({"action": "steer"}, "human"), "resolved", NOW)
    assert demote_if_stale(fresh, NOW + timedelta(days=30)).status == "confirmed"


def hist(tier, action, n, good, conf=0.9):
    return [LabelledVerdict(tier, action, conf, "resolved" if i < good else "recurred") for i in range(n)]


def test_auto_action_policy():
    s = CalibrationSettings()
    none = lambda: []
    assert not auto_allowed(1, "abort_run", 0.99, s, none)
    assert not auto_allowed(0, "abort_run", None, s, none)
    assert auto_allowed(1, "steer", 0.9, s, none) and not auto_allowed(1, "steer", 0.8, s, none)
    assert auto_allowed(2, "continue", 0.7, s, none)
    assert auto_allowed(0, "steer", None, s, none)
    assert not auto_allowed(1, "restart_node", 0.99, s, none)
    assert not auto_allowed(1, "restart_node", 0.99, s, lambda: hist(1, "restart_node", 19, 19))
    assert auto_allowed(1, "restart_node", 0.99, s, lambda: hist(1, "restart_node", 20, 16))
    assert not auto_allowed(1, "restart_node", 0.99, s, lambda: hist(1, "restart_node", 20, 15))
    assert auto_allowed(0, "restart_node", None, s, lambda: hist(2, "restart_node", 20, 20))
    assert auto_allowed(2, "abort_run", 0.9, s, lambda: hist(2, "abort_run", 20, 20))


def test_report_suggests_threshold():
    s = CalibrationSettings()
    vs = [LabelledVerdict(1, "steer", 0.5, "recurred")] * 5 + [LabelledVerdict(1, "steer", 0.95, "resolved")] * 5
    (row,) = report(vs, s)
    assert row.count == 10 and row.precision == 1.0 and row.suggested_threshold == 0.95
