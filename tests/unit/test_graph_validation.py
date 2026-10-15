"""Graph registration rejects each case in spec Section 7.10."""

import pytest

from factory.domain import graphs as builtin  # noqa: F401
from factory.domain.graph import Graph, GraphError, get_graph, register_graph


def base():
    g = Graph("t")
    g.node("Start", "start").node("Impl", "codergen").node("Verify", "verify", goal_gate=True)
    g.node("Exit", "exit")
    g.edge("Start", "Impl").edge("Impl", "Verify").edge("Verify", "Exit", "outcome=success")
    g.edge("Verify", "Impl", "outcome=fail")
    return g


def test_base_is_valid():
    base().validate()


def test_builtin_graphs_are_valid():
    for name in ("default", "issue", "parallel-example"):
        get_graph(name)
        get_graph(name, approve_plan=True)


def expect_error(g, fragment):
    with pytest.raises(GraphError, match=fragment):
        g.validate()


def test_two_starts():
    g = base()
    g.node("Start2", "start")
    g.edge("Start2", "Impl")
    expect_error(g, "exactly one start")


def test_no_exit():
    g = Graph("t")
    g.node("Start", "start").node("A", "codergen")
    g.edge("Start", "A")
    expect_error(g, "exactly one terminal")


def test_unreachable_node():
    g = base()
    g.node("Island", "codergen")
    g.edge("Island", "Exit")
    expect_error(g, "not reachable from start")


def test_dead_end():
    g = base()
    g.node("Dead", "codergen")
    g.edge("Impl", "Dead", "outcome=partial_success")
    expect_error(g, "terminal is not reachable from node 'Dead'")


def test_goal_gate_must_be_verify():
    g = base()
    g.nodes["Impl"] = g.nodes["Impl"].__class__(id="Impl", type="codergen", goal_gate=True)
    expect_error(g, "is not a verify node")


def test_path_without_goal_gate():
    g = base()
    g.edge("Impl", "Exit", "outcome=partial_success")
    expect_error(g, "passes through no goal_gate")


def test_condition_must_parse():
    g = base()
    g.edge("Impl", "Verify", "nonsense==")
    expect_error(g, "condition does not parse")


def test_retry_target_must_exist():
    g = base()
    g.nodes["Verify"] = g.nodes["Verify"].__class__(id="Verify", type="verify", goal_gate=True, retry_target="Nope")
    expect_error(g, "retry_target 'Nope' does not exist")
    g2 = base()
    g2.retry_target = "Missing"
    expect_error(g2, "graph retry_target")


def test_publish_requires_seal():
    g = Graph("t")
    g.node("Start", "start").node("Impl", "codergen").node("Verify", "verify", goal_gate=True)
    g.node("Pub", "publish_pr").node("Exit", "exit")
    g.edge("Start", "Impl").edge("Impl", "Verify").edge("Verify", "Pub", "outcome=success")
    g.edge("Verify", "Impl", "outcome=fail").edge("Pub", "Exit")
    expect_error(g, "passes through no seal")
    g.node("Seal", "seal")
    g.edges = [e for e in g.edges if not (e.src == "Verify" and e.to == "Pub")]
    g.edge("Verify", "Seal", "outcome=success").edge("Seal", "Pub")
    g.validate()


def test_register_validates_immediately():
    def bad(**_):
        g = base()
        g.node("Island", "codergen")
        return g

    with pytest.raises(GraphError):
        register_graph("bad", bad)
