"""Built-in graphs (spec Section 9)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from factory.domain.graph import Graph, register_graph
from factory.domain.prompts import (
    AUTHOR_ACCEPTANCE_PROMPT,
    IMPLEMENT_PROMPT,
    PLAN_PROMPT,
    REPAIR_TESTS_PROMPT,
    REVIEW_PROMPT,
)


def same_sha(ctx: Mapping[str, Any]) -> bool:
    shas = [ctx.get(k) for k in ("verify.sha", "seal.sha", "review.sha", "ci.sha", "merge.pr_head_sha")]
    return all(shas) and len(set(shas)) == 1


def _front(g: Graph, approve_plan: bool) -> Graph:
    g.node("Start", "start")
    g.node("Plan", "codergen", role="plan", prompt=PLAN_PROMPT, fidelity="truncate")
    g.node("AuthorAcceptance", "codergen", role="author_acceptance", prompt=AUTHOR_ACCEPTANCE_PROMPT,
           fidelity="compact")
    g.node("CheckRed", "check_red", options={"budget": 2})
    g.node("Implement", "codergen", role="implement", prompt=IMPLEMENT_PROMPT, fidelity="summary:medium")
    g.node("Verify", "verify", goal_gate=True, retry_target="Implement")
    # Implement reported a locked test as wrong: repair just that test and keep the implementation.
    g.node("RepairTests", "repair_tests", role="author_acceptance", prompt=REPAIR_TESTS_PROMPT, fidelity="compact")
    g.node("Exit", "exit")
    g.edge("Start", "Plan")
    g.edge("Plan", "AuthorAcceptance")
    if approve_plan:
        g.node("ApprovePlan", "wait.human", prompt="Approve the plan and acceptance tests before Implement starts.")
        g.edge("AuthorAcceptance", "ApprovePlan")
        g.edge("ApprovePlan", "CheckRed", label="approve")
        g.edge("ApprovePlan", "Plan", label="steer")
    else:
        g.edge("AuthorAcceptance", "CheckRed")
    g.edge("CheckRed", "Implement", "context.checkred.result=red")
    g.edge("CheckRed", "AuthorAcceptance", "context.checkred.result=vacuous")
    g.edge("CheckRed", "AuthorAcceptance", "context.checkred.result=invalid")
    g.edge("Implement", "Verify")
    g.edge("Verify", "RepairTests", "outcome=fail && context.verify.repairable=true", weight=10)
    g.edge("RepairTests", "Implement")
    g.edge("Verify", "Implement", "outcome=fail")
    return g


def default_graph(approve_plan: bool = False, review: bool = False) -> Graph:
    g = _front(Graph("default"), approve_plan)
    if review:
        g.node("Review", "review", prompt=REVIEW_PROMPT)
        g.edge("Verify", "Review", "outcome=success")
        g.edge("Review", "Exit", "context.review.decision=approve")
        g.edge("Review", "Implement", "context.review.decision=request_changes")
    else:
        g.edge("Verify", "Exit", "outcome=success")
    return g


def issue_graph(approve_plan: bool = False, review: bool = True) -> Graph:
    g = _front(Graph("issue"), approve_plan)
    g.node("Review", "review", prompt=REVIEW_PROMPT)
    g.node("Seal", "seal")
    g.node("PublishPR", "publish_pr")
    g.node("AwaitCI", "await_ci")
    g.node("Merge", "merge")
    g.edge("Verify", "Review", "outcome=success")
    g.edge("Review", "Seal", "context.review.decision=approve")
    g.edge("Review", "Implement", "context.review.decision=request_changes")
    g.edge("Seal", "PublishPR", "context.seal.changed=false")
    g.edge("Seal", "Verify", "context.seal.changed=true")
    g.edge("PublishPR", "AwaitCI")
    g.edge("AwaitCI", "Merge", "context.ci.result=success")
    g.edge("AwaitCI", "Implement", "context.ci.result=failure")
    g.edge("AwaitCI", "Merge", "context.ci.result=stale_base")
    g.edge("Merge", "Exit", "context.merge.result=merged")
    g.edge("Merge", "Verify", "context.merge.result=updated")
    g.edge("Merge", "Implement", "context.merge.result=conflict")
    g.exit_check("same_sha", "Merge", same_sha)
    return g


def parallel_example_graph(approve_plan: bool = False, review: bool = False) -> Graph:
    """A hand-authored graph with a parallel fan-out of read-only branches (used by the UI tests)."""
    g = Graph("parallel-example")
    g.node("Start", "start")
    g.node("Survey", "parallel")
    g.node("ListFiles", "tool", options={"command": "git ls-files | head -200", "mutating": False})
    g.node("CountLines", "tool", options={"command": "git ls-files | xargs wc -l | tail -1", "mutating": False})
    g.node("Join", "parallel.fan_in")
    g.node("Implement", "codergen", role="implement", prompt=IMPLEMENT_PROMPT, fidelity="summary:high")
    g.node("Verify", "verify", goal_gate=True, retry_target="Implement")
    g.node("Exit", "exit")
    g.edge("Start", "Survey")
    g.edge("Survey", "ListFiles")
    g.edge("Survey", "CountLines")
    g.edge("ListFiles", "Join")
    g.edge("CountLines", "Join")
    g.edge("Join", "Implement")
    g.edge("Implement", "Verify")
    g.edge("Verify", "Exit", "outcome=success")
    g.edge("Verify", "Implement", "outcome=fail")
    return g


def register_builtin_graphs() -> None:
    register_graph("default", default_graph)
    register_graph("issue", issue_graph)
    register_graph("parallel-example", parallel_example_graph)


register_builtin_graphs()
