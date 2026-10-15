"""Context fidelity (spec Section 7.8). Deterministic rendering from recorded events; no model."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

CAPS_TOKENS = {"truncate": None, "compact": 2_000, "summary:low": 600, "summary:medium": 1_500,
               "summary:high": 3_000}
CHARS_PER_TOKEN = 4
RESERVED_SHOWN = (
    "verify.failing_ids", "verify.failures", "verify.tamper", "review.decision", "review.findings",
    "ci.result", "ci.failures", "merge.conflicts", "checkred.result", "checkred.passing", "checkred.invalid",
    "plan.tasks", "plan.criteria", "plan.build",
)


@dataclass
class History:
    goal: str
    run_id: str
    nodes: list[dict[str, Any]] = field(default_factory=list)       # {"node", "status", "notes"}
    handoffs: list[str] = field(default_factory=list)
    tool_calls: list[str] = field(default_factory=list)


def resolve_fidelity(edge_fidelity: str | None, node_fidelity: str | None, graph_default: str | None) -> str:
    return edge_fidelity or node_fidelity or graph_default or "compact"


def _value(v: Any) -> str:
    text = v if isinstance(v, str) else json.dumps(v, default=str)
    return text if len(text) <= 4_000 else text[:4_000] + " ..."


def render(mode: str, hist: History, ctx: Mapping[str, Any]) -> str:
    header = [f"Goal: {hist.goal}", f"Run: {hist.run_id}"]
    if mode == "truncate":
        return "\n".join(header)
    entries: list[str] = []
    for n in hist.nodes:
        line = f"- {n['node']}: {n['status']}"
        if n.get("notes") and mode != "summary:low":
            line += f" — {n['notes']}"
        entries.append(line)
    values = []
    for key in RESERVED_SHOWN:
        if key in ctx and ctx[key] not in (None, "", [], {}):
            values.append(f"- {key}: {_value(ctx[key])}")
    if mode in ("summary:medium", "summary:high", "compact"):
        values += [f"- {k}: {_value(v)}" for k, v in sorted(ctx.items()) if k.startswith("agent.")]
    handoffs = [f"- {h}" for h in hist.handoffs]
    tools = [f"- {t}" for t in hist.tool_calls] if mode == "summary:high" else []

    cap = CAPS_TOKENS.get(mode)

    def assemble() -> str:
        parts = list(header)
        if entries:
            parts += ["", "Completed stages:", *entries]
        if values:
            parts += ["", "Context:", *values]
        if handoffs:
            parts += ["", "Messages:", *handoffs]
        if tools:
            parts += ["", "Tool calls:", *tools]
        return "\n".join(parts)

    text = assemble()
    if cap is None:
        return text
    limit = cap * CHARS_PER_TOKEN
    # Drop entries oldest-first until the rendering fits.
    for bucket in (tools, entries, handoffs, values):
        while len(text) > limit and bucket:
            bucket.pop(0)
            text = assemble()
    return text[:limit]
