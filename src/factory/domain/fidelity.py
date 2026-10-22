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


VALUE_CHARS = 4_000


def _value(v: Any) -> str:
    text = v if isinstance(v, str) else json.dumps(v, default=str)
    return text if len(text) <= VALUE_CHARS else text[:VALUE_CHARS] + " ..."


def _ci_failures(failures: list[dict[str, Any]]) -> str:
    """A failed step's log ends with the error (and Factory's SonarQube report); its head is image pulls and setup."""
    share = VALUE_CHARS // max(1, len(failures))
    parts = []
    for f in failures:
        log = str(f.get("log", ""))
        if len(log) > share:
            log = "... " + log[len(log) - share:]
        parts.append(f"[{f.get('step')}]\n{log}")
    return "\n".join(parts)


PROBLEM_KEYS = ("verify.failing_ids", "verify.failures", "review.decision", "review.findings", "ci.result",
                "ci.failures", "merge.conflicts")
OUTPUT_TAIL = 4_000
COMMAND_TAIL = 1_500


def _tail(text: str, n: int) -> str:
    return text if len(text) <= n else "... " + text[len(text) - n:]


def what_to_fix(ctx: Mapping[str, Any]) -> str:
    """What the last Verify, Review, CI run and merge left open, in full. It goes into Implement's prompt rather than
    the run context, whose budget a real plan fills: in all 46 recorded retry rounds the trimming dropped these."""
    parts = []
    failing = ctx.get("verify.failing_ids") or []
    if failing:
        failures = ctx.get("verify.failures") or []
        lines = ["Verify failed on these checks:"]
        for f in failures:
            kind, tid = f.get("kind"), f.get("id")
            if kind in ("build", "lint", "config"):
                lines.append(f"- {tid}, which failed with:\n{_tail(str(f.get('output', '')), COMMAND_TAIL)}")
            elif kind == "acceptance" and f.get("status") == "skip":
                lines.append(f"- {tid}: skipped ({f.get('reason') or 'no reason given'}); {f.get('note', '')}")
            elif kind == "acceptance":
                lines.append(f"- {tid}: {f.get('status')}")
            elif kind == "regression":
                lines.append(f"- {tid}: {f.get('status')}, but {f.get('baseline')} before this change (a regression)")
        listed = {f.get("id") for f in failures}
        lines += [f"- {tid}" for tid in failing if tid not in listed]
        output = next((f.get("output", "") for f in failures if f.get("kind") == "output"), "")
        if output:
            lines.append(f"The end of the test output:\n{_tail(str(output), OUTPUT_TAIL)}")
        parts.append("\n".join(lines))
    if ctx.get("review.decision") == "request_changes":
        lines = ["Review requested changes:"]
        for f in ctx.get("review.findings") or []:
            if f.get("severity") != "blocking":
                continue
            where = f.get("path") or "general"
            if f.get("path") and f.get("line"):
                where += f":{f['line']}"
            lines.append(f"- {where}: {f.get('message', '')}")
        parts.append("\n".join(lines))
    if ctx.get("ci.result") == "failure" and ctx.get("ci.failures"):
        parts.append("CI failed. The end of each failed step's log:\n" + _ci_failures(ctx["ci.failures"]))
    if ctx.get("merge.conflicts"):
        parts.append("Merging the base branch conflicts in:\n" + "\n".join(f"- {p}" for p in ctx["merge.conflicts"]))
    if not parts:
        return ""
    return "## What to fix\nYou were sent back with these problems open. Fix them all.\n\n" + "\n\n".join(parts)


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
            shown = _ci_failures(ctx[key]) if key == "ci.failures" and isinstance(ctx[key], list) else _value(ctx[key])
            values.append(f"- {key}: {shown}")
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
