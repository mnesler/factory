"""Graph model, builder and validation (spec Sections 7.1, 7.2, 7.10)."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from factory.domain.conditions import ConditionError, parse_condition

NODE_TYPES = frozenset({
    "start", "exit", "codergen", "conditional", "parallel", "parallel.fan_in", "wait.human",
    "tool", "verify", "check_red", "repair_tests", "judge", "review", "seal", "publish_pr", "await_ci", "merge",
})
DELIVERY_TYPES = frozenset({"publish_pr", "await_ci", "merge"})
FIDELITY_MODES = frozenset({"truncate", "compact", "summary:low", "summary:medium", "summary:high"})
DEFAULT_MODEL_ROLE = {"codergen": "codergen", "judge": "tier2", "review": "review"}


class GraphError(ValueError):
    pass


@dataclass(frozen=True)
class Node:
    id: str
    type: str
    prompt: str = ""
    model_role: str | None = None
    goal_gate: bool = False
    retry_target: str | None = None
    fallback_retry_target: str | None = None
    max_retries: int = 0
    fidelity: str | None = None
    # Factory-specific behaviour of a codergen node: "plan", "author_acceptance", "implement" or None.
    role: str | None = None
    # Node-type options: e.g. {"command": "..."} for a tool node, {"budget": 2} for check_red.
    options: Mapping[str, Any] = field(default_factory=dict)

    @property
    def resolved_model_role(self) -> str:
        return self.model_role or DEFAULT_MODEL_ROLE.get(self.type, "codergen")


@dataclass(frozen=True)
class Edge:
    src: str
    to: str
    condition: str | None = None
    label: str = ""
    weight: int = 0
    fidelity: str | None = None


@dataclass(frozen=True)
class ExitCheck:
    """A pure predicate over recorded context, evaluated by `node` before its side effect and at exit."""

    name: str
    node: str
    predicate: Callable[[Mapping[str, Any]], bool]


@dataclass
class Graph:
    name: str
    nodes: dict[str, Node] = field(default_factory=dict)
    edges: list[Edge] = field(default_factory=list)
    retry_target: str | None = None
    fallback_retry_target: str | None = None
    default_fidelity: str | None = None
    exit_checks: list[ExitCheck] = field(default_factory=list)

    # ---- builder API
    def node(self, id: str, type: str, **attrs: Any) -> Graph:
        if id in self.nodes:
            raise GraphError(f"duplicate node id {id!r}")
        self.nodes[id] = Node(id=id, type=type, **attrs)
        return self

    def edge(self, src: str, to: str, condition: str | None = None, **attrs: Any) -> Graph:
        self.edges.append(Edge(src=src, to=to, condition=condition, **attrs))
        return self

    def exit_check(self, name: str, node: str, predicate: Callable[[Mapping[str, Any]], bool]) -> Graph:
        self.exit_checks.append(ExitCheck(name, node, predicate))
        return self

    # ---- queries
    def outgoing(self, node_id: str) -> list[Edge]:
        return [e for e in self.edges if e.src == node_id]

    def incoming(self, node_id: str) -> list[Edge]:
        return [e for e in self.edges if e.to == node_id]

    @property
    def start(self) -> Node:
        return next(n for n in self.nodes.values() if n.type == "start")

    @property
    def exit(self) -> Node:
        return next(n for n in self.nodes.values() if n.type == "exit")

    def by_role(self, role: str) -> Node | None:
        return next((n for n in self.nodes.values() if n.role == role), None)

    def checks_for(self, node_id: str) -> list[ExitCheck]:
        return [c for c in self.exit_checks if c.node == node_id]

    def is_linear(self) -> bool:
        return not any(n.type in ("parallel", "parallel.fan_in") for n in self.nodes.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "nodes": [
                {"id": n.id, "type": n.type, "role": n.role, "goal_gate": n.goal_gate,
                 "retry_target": n.retry_target}
                for n in self.nodes.values()
            ],
            "edges": [
                {"from": e.src, "to": e.to, "condition": e.condition, "label": e.label, "weight": e.weight}
                for e in self.edges
            ],
        }

    # ---- validation
    def validate(self) -> Graph:
        problems = validation_errors(self)
        if problems:
            raise GraphError(f"graph {self.name!r} is invalid: " + "; ".join(problems))
        return self


def _reachable(graph: Graph, start: str, removed: frozenset[str] = frozenset()) -> set[str]:
    seen, queue = set(), deque([start])
    while queue:
        cur = queue.popleft()
        if cur in seen or cur in removed:
            continue
        seen.add(cur)
        queue.extend(e.to for e in graph.outgoing(cur))
    return seen


def validation_errors(graph: Graph) -> list[str]:
    errs: list[str] = []
    for n in graph.nodes.values():
        if n.type not in NODE_TYPES:
            errs.append(f"node {n.id!r} has unknown type {n.type!r}")
        if n.fidelity and n.fidelity not in FIDELITY_MODES:
            errs.append(f"node {n.id!r} has unknown fidelity {n.fidelity!r}")
    starts = [n for n in graph.nodes.values() if n.type == "start"]
    exits = [n for n in graph.nodes.values() if n.type == "exit"]
    if len(starts) != 1:
        errs.append(f"expected exactly one start node, found {len(starts)}")
    if len(exits) != 1:
        errs.append(f"expected exactly one terminal node, found {len(exits)}")
    for e in graph.edges:
        if e.src not in graph.nodes or e.to not in graph.nodes:
            errs.append(f"edge {e.src}->{e.to} references an unknown node")
        if e.condition is not None:
            try:
                parse_condition(e.condition)
            except ConditionError as exc:
                errs.append(f"edge {e.src}->{e.to}: condition does not parse: {exc}")
        if e.fidelity and e.fidelity not in FIDELITY_MODES:
            errs.append(f"edge {e.src}->{e.to} has unknown fidelity {e.fidelity!r}")
    for n in graph.nodes.values():
        for attr in ("retry_target", "fallback_retry_target"):
            target = getattr(n, attr)
            if target is not None and target not in graph.nodes:
                errs.append(f"node {n.id!r} {attr} {target!r} does not exist")
        if n.goal_gate and n.type != "verify":
            errs.append(f"goal_gate node {n.id!r} is not a verify node")
    for attr in ("retry_target", "fallback_retry_target"):
        target = getattr(graph, attr)
        if target is not None and target not in graph.nodes:
            errs.append(f"graph {attr} {target!r} does not exist")
    if errs or len(starts) != 1 or len(exits) != 1:
        return errs

    start, exit_ = starts[0].id, exits[0].id
    reachable = _reachable(graph, start)
    for n in graph.nodes:
        if n not in reachable:
            errs.append(f"node {n!r} is not reachable from start")
    for n in graph.nodes:
        if exit_ not in _reachable(graph, n):
            errs.append(f"terminal is not reachable from node {n!r}")
    gates = frozenset(n.id for n in graph.nodes.values() if n.goal_gate)
    if exit_ in _reachable(graph, start, gates):
        errs.append("a path from start to the terminal passes through no goal_gate node")
    seals = frozenset(n.id for n in graph.nodes.values() if n.type == "seal")
    unsealed = _reachable(graph, start, seals)
    for n in graph.nodes.values():
        if n.type == "publish_pr" and n.id in unsealed:
            errs.append(f"a path to publish_pr node {n.id!r} passes through no seal node")
    for check in graph.exit_checks:
        if check.node not in graph.nodes:
            errs.append(f"exit check {check.name!r} names unknown node {check.node!r}")
    return errs


# ---- registry

GraphBuilder = Callable[..., Graph]
_REGISTRY: dict[str, GraphBuilder] = {}


def register_graph(name: str, builder: GraphBuilder) -> None:
    """Register a graph builder. The graph is built and validated immediately, so a bad graph fails early."""
    builder().validate()
    _REGISTRY[name] = builder


def get_graph(name: str, **variant: Any) -> Graph:
    if name not in _REGISTRY:
        raise GraphError(f"unknown graph {name!r}")
    return _REGISTRY[name](**variant).validate()


def graph_names() -> list[str]:
    return sorted(_REGISTRY)
