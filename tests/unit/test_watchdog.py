"""Each Tier 0 signal trips on a crafted window and not on a paired near-miss (spec Section 11.3)."""

from factory.domain.watchdog import (
    ToolCall,
    ToolRound,
    Trip,
    WatchdogSettings,
    apply_cooldown,
    detect_ci_repeat,
    detect_error_cascade,
    detect_loop,
    detect_no_progress,
    detect_review_repeat,
    detect_stagnation,
    findings_signature,
)

S = WatchdogSettings()


def rounds(*calls_per_round, changed=False):
    return [ToolRound(i, list(cs), changed) for i, cs in enumerate(calls_per_round)]


def tc(tool="read_file", h="a", paths=None, err=None):
    return ToolCall(tool, h, paths or [], err)


def test_loop_identical_three_in_a_row():
    assert detect_loop(rounds([tc(h="x")], [tc(h="x")], [tc(h="x")]), S).signal == "loop"
    assert detect_loop(rounds([tc(h="x")], [tc(h="x")], [tc(h="y")]), S) is None


def test_loop_cycle_of_two_and_three():
    two = rounds(*[[tc(h=h)] for h in "abababab"[:6]])
    assert detect_loop(two, S).detail == "cycle of 2 x3"
    three = rounds(*[[tc(h=h)] for h in "abcabcabc"])
    assert detect_loop(three, S).detail == "cycle of 3 x3"
    near = rounds(*[[tc(h=h)] for h in "abcabcabd"])
    assert detect_loop(near, S) is None


def test_error_cascade():
    hit = rounds([tc(err="E1")], [tc()], [tc(err="E1")], [tc()], [tc(err="E1")])
    assert detect_error_cascade(hit, S).signal == "error_cascade"
    near = rounds([tc(err="E1")], [tc(err="E2")], [tc(err="E1")], [tc(err="E3")])
    assert detect_error_cascade(near, S) is None
    spread = rounds([tc(err="E1")], *[[tc()] for _ in range(10)], [tc(err="E1")], [tc(err="E1")])
    assert detect_error_cascade(spread, S) is None  # only 2 of the last 10


def test_stagnation_vs_exploration():
    stuck = rounds(*[[tc(h=str(i % 3), paths=["a.py"])] for i in range(21)])  # round 1 sees a.py first
    assert detect_stagnation(stuck, S, "codergen").signal == "stagnation"
    exploring = rounds(*[[tc(h=str(i), paths=[f"f{i}.py"])] for i in range(25)])
    assert detect_stagnation(exploring, S, "codergen") is None
    changing = [ToolRound(i, [tc(paths=["a.py"])], changed=(i == 10)) for i in range(25)]
    assert detect_stagnation(changing, S, "codergen") is None
    short = rounds(*[[tc(paths=["a.py"])] for _ in range(19)])
    assert detect_stagnation(short, S, "codergen") is None


def test_no_progress():
    assert detect_no_progress([3, 3, 3], ["a", "b", "c"], S).signal == "no_progress"
    assert detect_no_progress([3, 4, 3], ["a"], S).signal == "no_progress"
    assert detect_no_progress([3, 3, 2], ["a"], S) is None
    assert detect_no_progress([3, 3], ["a"], S) is None


def test_review_repeat():
    f1 = [{"severity": "blocking", "message": "Missing test on line 12", "path": "a.py"}]
    f1b = [{"severity": "blocking", "message": "Missing test on line 40", "path": "a.py"},
           {"severity": "nit", "message": "naming"}]
    f2 = [{"severity": "blocking", "message": "Wrong output format", "path": "b.py"}]
    assert detect_review_repeat([findings_signature(f1), findings_signature(f1b)]).signal == "review_repeat"
    assert detect_review_repeat([findings_signature(f1), findings_signature(f2)]) is None


def test_ci_repeat():
    assert detect_ci_repeat(["x", "x"]).signal == "ci_repeat"
    assert detect_ci_repeat(["x", "y"]) is None


def test_cooldown_suppresses_unless_severity_increases():
    t = Trip("loop", "loop:sig", severity=1)
    active, suppressed = apply_cooldown([t], {"loop:sig": {"until_round": 15, "severity": 1}}, 10)
    assert active == [] and suppressed == [t]
    active, _ = apply_cooldown([Trip("loop", "loop:sig", severity=2)], {"loop:sig": {"until_round": 15, "severity": 1}}, 10)
    assert len(active) == 1
    active, _ = apply_cooldown([t], {"loop:sig": {"until_round": 15, "severity": 1}}, 15)
    assert len(active) == 1
