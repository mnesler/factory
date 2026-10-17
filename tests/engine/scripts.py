"""Scripted model behaviours for engine tests."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic_ai.messages import ModelResponse, TextPart

from factory.testing import (
    IMPLEMENTATION,
    all_text,
    author,
    call,
    calls,
    finish,
    node_of,
    outcome,
    plan_response,
    step_of,
    user_text,
)

Handler = Callable[[int, list, Any], ModelResponse]


class Script:
    """Per-node handlers; `visits[node]` counts fresh sessions (step 0) per node."""

    def __init__(self, **handlers: Handler):
        self.handlers = {"Plan": lambda s, m, i: plan_response(i),
                         "AuthorAcceptance": lambda s, m, i: author(i, m, s),
                         "Implement": implement_ok, **handlers}
        self.visits: dict[str, int] = {}
        self.calls: list[tuple[str, str, int]] = []
        self.judge: Callable[[str, list, Any], ModelResponse] = lambda role, m, i: finish(
            i, action="continue", rationale="scripted", confidence=0.5)
        self.review: Callable[[list, Any], ModelResponse] = lambda m, i: finish(
            i, decision="approve", findings=[], rationale="ok")
        self.triage: Callable[[list, Any], ModelResponse] = default_triage
        self.postmortem: Callable[[list, Any], ModelResponse] = lambda m, i: finish(
            i, outcome_quality="clean", root_cause="flaky", narrative="scripted", lessons=[])

    def __call__(self, role: str, messages: list, info: Any) -> ModelResponse:
        if role in ("tier1", "tier2"):
            self.calls.append((role, "", 0))
            return self.judge(role, messages, info)
        if role == "review":
            self.calls.append((role, "", 0))
            return self.review(messages, info)
        if role == "triage":
            self.calls.append((role, "", 0))
            return self.triage(messages, info)
        if role == "postmortem":
            self.calls.append((role, "", 0))
            return self.postmortem(messages, info)
        node, step = node_of(info), step_of(messages)
        self.calls.append((role, node, step))
        if step == 0:
            self.visits[node] = self.visits.get(node, 0) + 1
        h = self.handlers.get(node)
        if h is None:
            return ModelResponse(parts=[TextPart(f"no handler for {node}")])
        return h(step, messages, info) if h.__code__.co_argcount == 3 else h(step, messages, info, self)

    def visit(self, node: str) -> int:
        return self.visits.get(node, 0)


def default_triage(messages: list, info: Any) -> ModelResponse:
    import re

    text = all_text(messages)
    logs = re.search(r'<untrusted source="logs">\n(.*?)\n</untrusted>', text, re.S)
    evidence = [ln for ln in (logs.group(1).splitlines() if logs else []) if ln.strip()][:5]
    return finish(info, title="API returns 500 on /add", severity="high", summary="The add endpoint fails",
                  evidence=evidence, acceptance_criteria=["GET /add?a=1&b=2 returns 3"], reproduction="curl /add")


def implement_ok(step: int, messages: list, info: Any) -> ModelResponse:
    if step == 0:
        return call("write_file", path="calc.py", content=IMPLEMENTATION)
    return outcome(info, notes="implemented")


__all__ = [
    "IMPLEMENTATION",
    "Script",
    "all_text",
    "author",
    "call",
    "calls",
    "finish",
    "implement_ok",
    "outcome",
    "plan_response",
    "user_text",
]
