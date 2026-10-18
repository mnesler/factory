from factory.domain.fidelity import History, render, resolve_fidelity
from factory.domain.issue import Criterion, PlanOutput, criteria_differences, parse_issue

BODY = """## Goal
Solve TSP.

## Context
Base: develop

## Acceptance criteria
- [ ] AC1: reads a TSV of coordinates
- [x] AC2: prints the tour length

## Out of scope
GUI
"""


def test_parse_issue():
    spec = parse_issue("TSP", BODY, ["complexity:simple"])
    assert [c.id for c in spec.criteria] == ["AC1", "AC2"]
    assert spec.base == "develop" and spec.out_of_scope == "GUI"
    assert parse_issue("x", "## Goal\nno criteria") is None
    assert parse_issue("x", "## Acceptance criteria\nnothing here") is None


def test_plan_criteria_check():
    human = parse_issue("TSP", BODY).criteria
    ok = PlanOutput(tasks=[], build="", criteria=[*human, Criterion(id="D1", text="extra", source="derived")])
    assert criteria_differences(ok, human) == []
    spaced = PlanOutput(tasks=[], build="", criteria=[Criterion(id="AC1", text="reads  a TSV of\ncoordinates"),
                                                     human[1]])
    assert criteria_differences(spaced, human) == []
    dropped = PlanOutput(tasks=[], build="", criteria=[human[0]])
    assert "AC2 is missing" in criteria_differences(dropped, human)[0]
    reworded = PlanOutput(tasks=[], build="", criteria=[human[0], Criterion(id="AC2", text="prints length")])
    assert "reworded" in criteria_differences(reworded, human)[0]


def test_fidelity_resolution_and_caps():
    assert resolve_fidelity(None, None, None) == "compact"
    assert resolve_fidelity("truncate", "summary:high", "compact") == "truncate"
    h = History(goal="g", run_id="r", nodes=[{"node": f"N{i}", "status": "SUCCESS", "notes": "x" * 200}
                                             for i in range(300)])
    assert render("truncate", h, {}) == "Goal: g\nRun: r"
    low = render("summary:low", h, {"verify.failing_ids": ["a"]})
    assert len(low) <= 600 * 4 and "verify.failing_ids" in low
    assert "N299" in low and "N0:" not in low  # oldest dropped first


def test_ci_failure_logs_keep_their_tail():
    log = "Pulling sonar-scanner-cli\n" * 500 + "==== Why the SonarQube quality gate failed ====\n- Dockerfile:12 [S7031]"
    out = render("summary:medium", History(goal="g", run_id="r"),
                 {"ci.failures": [{"step": "sonar-scan", "log": log}]})
    assert "[sonar-scan]" in out and "Dockerfile:12 [S7031]" in out
    assert len(out) <= 1_500 * 4
