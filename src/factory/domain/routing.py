"""Pure routing functions (spec Sections 7.3, 7.4, 7.6, 7.7)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from factory.domain.conditions import evaluate_condition
from factory.domain.graph import Edge, Graph, Node
from factory.domain.outcome import Outcome, StageStatus

# Keys only the router writes.
ROUTER_KEYS = ("graph.", "internal.")
ROUTER_EXACT = frozenset({"run_id", "outcome", "preferred_label", "current_node", "last_stage"})
# Prefixes owned by one node type each.
NODE_TYPE_PREFIXES = {
    "verify": ("verify.",),
    "review": ("review.",),
    "await_ci": ("ci.",),
    "merge": ("merge.",),
    "check_red": ("checkred.",),
    "seal": ("seal.",),
    "parallel.fan_in": ("parallel.",),
}
ROLE_PREFIXES = {"plan": ("plan.",)}


def normalize_label(label: str) -> str:
    s = (label or "").strip().lower()
    s = re.sub(r"^\[[a-z0-9]\]\s+", "", s)
    s = re.sub(r"^[a-z0-9]\)\s+", "", s)
    s = re.sub(r"^[a-z0-9]\s+-\s+", "", s)
    return s.strip()


def best_by_weight_then_lexical(edges: list[Edge]) -> Edge:
    return sorted(edges, key=lambda e: (-e.weight, e.to))[0]


def select_edge(node: Node, outcome: Outcome, ctx: Mapping[str, Any], graph: Graph) -> Edge | None:
    edges = graph.outgoing(node.id)
    matched = [e for e in edges if e.condition and evaluate_condition(e.condition, outcome, ctx)]
    if matched:
        return best_by_weight_then_lexical(matched)
    unconditional = [e for e in edges if not e.condition]
    if outcome.preferred_label:
        want = normalize_label(outcome.preferred_label)
        for e in unconditional:
            if normalize_label(e.label) == want:
                return e
    for target in outcome.suggested_next_ids:
        for e in unconditional:
            if e.to == target:
                return e
    if unconditional:
        return best_by_weight_then_lexical(unconditional)
    return None


@dataclass(frozen=True)
class Decision:
    kind: str  # "retry" | "goto" | "fail"
    target: str | None = None
    edge: Edge | None = None
    reason: str | None = None


def retry_key(node_id: str) -> str:
    return f"internal.retry_count.{node_id}"


def next_node(node: Node, outcome: Outcome, ctx: Mapping[str, Any], graph: Graph) -> Decision:
    """Routing precedence 2-4 of Section 7.4 (control actions are applied by the caller first)."""
    status = outcome.status
    if status == StageStatus.RETRY:
        if int(ctx.get(retry_key(node.id), 0)) < node.max_retries:
            return Decision("retry", node.id)
        status = StageStatus.FAIL
    if status == StageStatus.FAIL:
        return route_failure(node, outcome, ctx, graph)
    edge = select_edge(node, outcome, ctx, graph)
    if edge is None:
        return Decision("fail", reason=f"no outgoing edge from {node.id!r}")
    return Decision("goto", edge.to, edge)


def route_failure(node: Node, outcome: Outcome, ctx: Mapping[str, Any], graph: Graph) -> Decision:
    failed = outcome.model_copy(update={"status": StageStatus.FAIL})
    matched = [
        e for e in graph.outgoing(node.id)
        if e.condition and "outcome" in e.condition and evaluate_condition(e.condition, failed, ctx)
    ]
    if matched:
        edge = best_by_weight_then_lexical(matched)
        return Decision("goto", edge.to, edge)
    for target in (node.retry_target, node.fallback_retry_target):
        if target:
            return Decision("goto", target)
    return Decision("fail", reason=outcome.failure_reason or f"node {node.id!r} failed")


def unmet_goal_gates(graph: Graph, outcomes: Mapping[str, str]) -> list[Node]:
    """Visited goal-gate nodes whose latest outcome is not a success. `outcomes` maps node id -> status."""
    unmet = []
    for n in graph.nodes.values():
        if n.goal_gate and n.id in outcomes and not StageStatus(outcomes[n.id]).succeeded:
            unmet.append(n)
    return unmet


def unvisited_goal_gates(graph: Graph, outcomes: Mapping[str, str]) -> list[Node]:
    return [n for n in graph.nodes.values() if n.goal_gate and n.id not in outcomes]


def goal_gate_retry_target(node: Node, graph: Graph) -> str | None:
    for target in (node.retry_target, node.fallback_retry_target, graph.retry_target,
                   graph.fallback_retry_target):
        if target:
            return target
    return None


def check_goal_gates(graph: Graph, outcomes: Mapping[str, str]) -> tuple[bool, str | None]:
    """Returns (ok, retry target). A target of None with ok=False means the run fails."""
    unmet = unmet_goal_gates(graph, outcomes)
    if not unmet:
        return True, None
    return False, goal_gate_retry_target(unmet[0], graph)


def key_allowed(node: Node, key: str) -> bool:
    """Who may write which context key (Section 7.3)."""
    if node.type in ("codergen", "judge"):
        # The plan role's `plan.*` keys come from the typed PlanOutput via the executor, never from free-form
        # agent context updates (the plan agent has no Outcome).
        return key.startswith(f"agent.{node.id}.") or key.startswith(ROLE_PREFIXES.get(node.role or "", ("\0",)))
    if key in ROUTER_EXACT or key.startswith(ROUTER_KEYS):
        return False
    owned = NODE_TYPE_PREFIXES.get(node.type, ()) + ROLE_PREFIXES.get(node.role or "", ())
    reserved = [p for prefixes in (*NODE_TYPE_PREFIXES.values(), *ROLE_PREFIXES.values()) for p in prefixes]
    return not any(key.startswith(p) and p not in owned for p in reserved)


def allowed_updates(node: Node, outcome: Outcome) -> tuple[dict[str, Any], list[str]]:
    kept, dropped = {}, []
    for key, value in outcome.context_updates.items():
        if key_allowed(node, key):
            kept[key] = value
        else:
            dropped.append(key)
    return kept, dropped
