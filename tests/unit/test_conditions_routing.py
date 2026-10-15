"""Edge selection, the condition language, failure routing and goal gates (spec Sections 7.4-7.7)."""

import pytest

from factory.domain.conditions import ConditionError, evaluate_condition, parse_condition
from factory.domain.graph import Graph
from factory.domain.outcome import Outcome, StageStatus
from factory.domain.routing import (
    allowed_updates,
    check_goal_gates,
    next_node,
    normalize_label,
    select_edge,
)

S, F, R, P, K = (StageStatus.SUCCESS, StageStatus.FAIL, StageStatus.RETRY, StageStatus.PARTIAL_SUCCESS,
                 StageStatus.SKIPPED)


def o(status=S, **kw):
    return Outcome(status=status, **kw)


@pytest.mark.parametrize("expr,outcome,ctx,expected", [
    ("outcome=success", o(S), {}, True),
    ("outcome=success", o(F), {}, False),
    ("outcome=fail", o(F), {}, True),
    ("outcome=partial_success", o(P), {}, True),
    ("outcome!=success", o(F), {}, True),
    ("context.review.decision=approve", o(), {"review.decision": "approve"}, True),
    ("context.review.decision=approve", o(), {"review.decision": "Approve"}, False),  # case-sensitive
    ('context.x=""', o(), {}, True),
    ("context.ci.result!=success", o(), {"ci.result": "failure"}, True),
    ("context.flag", o(), {"flag": True}, True),
    ("context.flag", o(), {"flag": False}, False),
    ("context.flag", o(), {"flag": "0"}, False),
    ("context.flag", o(), {}, False),
    ("outcome=success && context.a=1", o(), {"a": 1}, True),
    ("outcome=success && context.a=1", o(), {"a": 2}, False),
    ("preferred_label=approve", o(preferred_label="approve"), {}, True),
    ('context.msg="a b:c"', o(), {"msg": "a b:c"}, True),
    ("context.seal.changed=false", o(), {"seal.changed": False}, True),
])
def test_condition_evaluation(expr, outcome, ctx, expected):
    assert evaluate_condition(expr, outcome, ctx) is expected


@pytest.mark.parametrize("bad", ["", "context.missing=", "foo=bar", "outcome==x", "context.=x", "outcome=a b", 'context.a="x',
                                 "outcome=success ||  outcome=fail", "outcome=success &&"])
def test_condition_parse_errors(bad):
    with pytest.raises(ConditionError):
        parse_condition(bad)


def g():
    graph = Graph("t")
    for n in ("A", "B", "C", "D"):
        graph.node(n, "conditional")
    return graph


def test_condition_match_beats_everything_and_weight_then_lexical():
    graph = g()
    graph.edge("A", "C", "outcome=success", weight=1)
    graph.edge("A", "B", "outcome=success", weight=1)
    graph.edge("A", "D", weight=10, label="go")
    e = select_edge(graph.nodes["A"], o(preferred_label="go"), {}, graph)
    assert e.to == "B"  # condition match first; equal weight -> lexical


def test_preferred_label_with_normalization():
    graph = g()
    graph.edge("A", "B", label="[Y] Approve")
    graph.edge("A", "C", label="R) Reject", weight=5)
    assert select_edge(graph.nodes["A"], o(preferred_label="approve"), {}, graph).to == "B"
    assert select_edge(graph.nodes["A"], o(preferred_label=" REJECT "), {}, graph).to == "C"
    assert normalize_label("Y - Yes please") == "yes please"


def test_suggested_next_ids_in_order():
    graph = g()
    graph.edge("A", "B")
    graph.edge("A", "C")
    graph.edge("A", "D", weight=9)
    assert select_edge(graph.nodes["A"], o(suggested_next_ids=["X", "C", "B"]), {}, graph).to == "C"


def test_weight_then_lexical_tiebreak():
    graph = g()
    graph.edge("A", "D", weight=2)
    graph.edge("A", "C", weight=2)
    graph.edge("A", "B", weight=1)
    assert select_edge(graph.nodes["A"], o(), {}, graph).to == "C"


def test_no_edge():
    graph = g()
    graph.edge("A", "B", "outcome=fail")
    assert select_edge(graph.nodes["A"], o(), {}, graph) is None
    assert next_node(graph.nodes["A"], o(), {}, graph).kind == "fail"


def test_fail_never_takes_unconditional_edge():
    graph = Graph("t")
    graph.node("Implement", "codergen")
    graph.node("Verify", "verify")
    graph.edge("Implement", "Verify")
    d = next_node(graph.nodes["Implement"], o(F, failure_reason="boom"), {}, graph)
    assert d.kind == "fail" and d.reason == "boom"


def test_failure_routing_order():
    graph = Graph("t")
    graph.node("A", "codergen", retry_target="C", fallback_retry_target="D")
    for n in ("B", "C", "D"):
        graph.node(n, "conditional")
    graph.edge("A", "B")
    assert next_node(graph.nodes["A"], o(F), {}, graph).target == "C"
    graph.edge("A", "D", "outcome=fail")
    assert next_node(graph.nodes["A"], o(F), {}, graph).target == "D"
    graph2 = Graph("t2")
    graph2.node("A", "codergen", fallback_retry_target="D")
    graph2.node("D", "conditional")
    assert next_node(graph2.nodes["A"], o(F), {}, graph2).target == "D"


def test_retry_with_and_without_budget():
    graph = Graph("t")
    graph.node("A", "codergen", max_retries=2)
    graph.node("B", "conditional")
    graph.edge("A", "B")
    assert next_node(graph.nodes["A"], o(R), {"internal.retry_count.A": 1}, graph).kind == "retry"
    d = next_node(graph.nodes["A"], o(R), {"internal.retry_count.A": 2}, graph)
    assert d.kind == "fail"  # exhausted retries are routed like FAIL; unconditional edge not taken


def test_skipped_and_partial_success_route_normally():
    graph = g()
    graph.edge("A", "B")
    assert next_node(graph.nodes["A"], o(K), {}, graph).target == "B"
    assert next_node(graph.nodes["A"], o(P), {}, graph).target == "B"


def test_goal_gates():
    graph = Graph("t", retry_target="R")
    graph.node("V", "verify", goal_gate=True, retry_target="I")
    graph.node("W", "verify", goal_gate=True)
    graph.node("I", "codergen")
    graph.node("R", "codergen")
    assert check_goal_gates(graph, {"V": "SUCCESS"}) == (True, None)
    assert check_goal_gates(graph, {"V": "PARTIAL_SUCCESS"}) == (True, None)
    assert check_goal_gates(graph, {"V": "FAIL"}) == (False, "I")
    assert check_goal_gates(graph, {"V": "SUCCESS", "W": "FAIL"}) == (False, "R")
    bare = Graph("t")
    bare.node("V", "verify", goal_gate=True)
    assert check_goal_gates(bare, {"V": "FAIL"}) == (False, None)


def test_reserved_keys_are_dropped_from_agent_outcomes():
    graph = Graph("t")
    graph.node("Implement", "codergen")
    graph.node("Verify", "verify")
    out = o(context_updates={"internal.round": 0, "review.decision": "approve", "agent.Implement.note": "x",
                             "agent.Other.x": 1, "outcome": "success", "run_id": "z", "graph.goal": "g"})
    kept, dropped = allowed_updates(graph.nodes["Implement"], out)
    assert kept == {"agent.Implement.note": "x"}
    assert set(dropped) == {"internal.round", "review.decision", "agent.Other.x", "outcome", "run_id", "graph.goal"}
    kept, _ = allowed_updates(graph.nodes["Verify"], o(context_updates={"verify.sha": "a", "review.sha": "b"}))
    assert kept == {"verify.sha": "a"}
