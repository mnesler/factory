"""The Coder port: an off-the-shelf coding agent that runs one codergen node inside the run's sandbox."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from factory.ports.sandbox import SandboxSpec

AGENT_PORT = 4096  # where an agent's server listens in the sandbox; the sandbox publishes it to the host


@dataclass(frozen=True)
class CoderRequest:
    run_id: str
    node_id: str
    model: str  # OpenRouter slug
    instructions: str  # the system prompt
    prompt: str
    schema: dict[str, Any]  # JSON Schema of the result the agent replies with, with no $ref
    sandbox: SandboxSpec
    # Paths the agent may not edit: exact paths and globs (the lock's test configuration).
    deny_edit: tuple[str, ...] = ()
    prices: dict[str, float] | None = None  # USD per million tokens: input, output, cache_read, cache_write
    routing: dict[str, Any] | None = None  # OpenRouter's `provider` object for the model (blocked hosts, pins)
    # Judges the agent's reply: None if acceptable, else what is wrong with it (the agent is told and tries again).
    check: Callable[[dict[str, Any]], str | None] | None = None
    timeout_s: float = 3600.0
    max_output_tokens: int = 200_000  # one response past this is a runaway: the run is aborted


@dataclass
class CoderTool:
    """One finished tool call, named as Factory's own tools are (read_file, edit_file, shell, ...)."""

    tool: str
    args: dict[str, Any]
    output: str
    error: bool
    duration_ms: int | None = None


@dataclass
class CoderAttempt:
    """One final reply the agent gave and what was wrong with it (None if it was accepted)."""

    reply: str
    problem: str | None = None


@dataclass
class CoderResult:
    output: dict[str, Any] | None = None  # the structured result, None when the agent never returned one
    error: str | None = None  # why there is no output, or what ended the session
    aborted: bool = False
    tokens: dict[str, int] = field(default_factory=lambda: {"input": 0, "output": 0, "requests": 0})
    cost: float = 0.0
    tools: list[CoderTool] = field(default_factory=list)
    attempts: list[CoderAttempt] = field(default_factory=list)


OnTool = Callable[[CoderTool], Awaitable[None]]


class Coder(Protocol):
    name: str
    needs_container: bool  # the agent runs in the run's container sandbox and cannot run on the host

    async def run(self, req: CoderRequest, on_tool: OnTool) -> CoderResult:
        """Run one node to its structured result. `on_tool` is awaited for every finished tool call."""
