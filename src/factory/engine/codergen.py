"""The `codergen` node (spec Section 8): a PydanticAI agent inside its own DBOS child workflow.

Model requests are DBOS steps (DBOSDurability); every tool call is an explicit DBOS step; Tier 0 and
`drain_handoffs` run between tool rounds in a capability's `before_model_request` hook.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import platform
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from dbos import DBOS, PropagateOtelContext, SetWorkflowID
from dbos._error import DBOSMaxStepRetriesExceeded
from pydantic_ai import Agent, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.durable_exec.dbos import DBOSDurability
from pydantic_ai.exceptions import ModelAPIError, ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.messages import ModelRequest, ModelResponse, UserPromptPart
from pydantic_ai.models import Model
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import merge_model_settings
from pydantic_ai.usage import UsageLimits

from factory.config import parse_duration
from factory.domain.issue import PlanOutput
from factory.domain.outcome import Outcome, StageStatus
from factory.domain.postmortem import NOTES_FILE, apply_overlays
from factory.domain.prompts import BASE_INSTRUCTIONS
from factory.engine.runtime import blocking, c, queue
from factory.engine.steps import (
    PauseCounter,
    deliver_handoff,
    drain_handoffs,
    human_pause,
    jsonable,
    record_event,
    record_trip,
    step_key,
)
from factory.engine.tier0 import settings as watchdog_settings
from factory.engine.tier0 import tier0_check
from factory.engine.tools import TOOL_STEPS
from factory.telemetry import run_id_for

PROJECT_INSTRUCTIONS_BUDGET = 32 * 1024
# Factory enforces no request or token budgets (spend is limited in OpenRouter; runaway sessions are caught by
# Tier 0 and the round cap), so PydanticAI's default 50-request limit is lifted.
NO_LIMITS = UsageLimits(request_limit=None)
log = logging.getLogger("factory.codergen")
_overrides: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("factory_model_overrides",
                                                                                     default=None)


class RestartNode(Exception):
    pass


class AbortRun(Exception):
    pass


STOP_POLL_SECONDS = 1.0


async def _stop_pending(run_id: str) -> bool:
    """A human's abort_run is waiting in the run's handoffs (peeked, not claimed)."""
    rows = await blocking(c().storage.handoffs.list, run_id)
    return any(r.get("status") == "pending" and r.get("kind") == "control"
               and (r.get("payload") or {}).get("action") == "abort_run" for r in rows)


async def _until_stopped(run_id: str, coro: Any) -> Any:
    """Await `coro`, but abandon it with AbortRun as soon as a stop request arrives.

    A stop is otherwise read between tool rounds, so a click during a long model call did nothing for as long as that
    call took (the Stop button looked dead).
    """
    task = asyncio.ensure_future(coro)
    while True:
        done, _ = await asyncio.wait({task}, timeout=STOP_POLL_SECONDS)
        if done:
            return task.result()
        if await _stop_pending(run_id):
            # Do not await the cancelled task: the model request is a DBOS step that finishes before the cancellation
            # lands, which is the wait this exists to avoid. Its outcome is discarded.
            task.cancel()
            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            raise AbortRun("stopped by user")


# ---------------------------------------------------------------- models


class RoleModel(WrapperModel):
    """Resolves the container's model for a role at request time, honouring per-run overrides."""

    def __init__(self, role: str):
        Model.__init__(self)
        self.role = role

    @property
    def wrapped(self) -> Model:  # type: ignore[override]
        factory = c().models
        slug = (_overrides.get() or {}).get(self.role)
        return factory.override_model(slug) if slug else factory.model_for(self.role)

    @wrapped.setter
    def wrapped(self, value: Model) -> None:  # WrapperModel's dataclass machinery may assign it
        pass

    async def request(self, messages: Any, model_settings: Any, model_request_parameters: Any) -> ModelResponse:
        """One model response, with output capped at `[models] max_output`.

        A response that hits the cap is almost always the model stuck repeating itself, and keeping it would put up to
        131K tokens of noise into the conversation (in one GLM 5.2 run that grew the prompt past the 1M context window
        in three responses). So it is thrown away and the request repeated: once at the cap, then once without one in
        case the answer really is that long. Three cut-off responses in a row fail the stage."""
        slug = self.wrapped.model_name
        cap = c().config.models.max_output_for(slug)
        sent: list[int | None] = []
        for limit in (cap, cap, None):
            settings = merge_model_settings(model_settings, {"max_tokens": limit} if limit else None)
            started = time.monotonic()
            response = await self._send(messages, settings, model_request_parameters)
            applied = limit or await _host_cap(slug, response)
            await record_model_request(self.role, response, int((time.monotonic() - started) * 1000), applied)
            sent.append(applied)
            if not is_cut_off(response, applied):
                return response
            log.warning("%s response cut off at %s output tokens; repeating the request", slug, applied)
        caps = ", ".join(f"{n:,}" if n else "the host's cap" for n in sent)
        raise UnexpectedModelBehavior(f"every response was cut off at the output limit ({caps} tokens); the model "
                                      "kept writing without finishing, usually from repeating itself")

    async def _send(self, messages: Any, settings: Any, model_request_parameters: Any) -> ModelResponse:
        """The request, with rate-limited and overloaded replies waited out (see `[models] rate_limit_wait`)."""
        cfg = c().config.models
        budget, delay, waited = parse_duration(cfg.rate_limit_wait), cfg.retry_interval_seconds, 0.0
        while True:
            try:
                return await super().request(messages, settings, model_request_parameters)
            except ModelHTTPError as exc:
                if exc.status_code not in RATE_LIMITED or waited >= budget:
                    raise
                asked = retry_after(exc)
                pause = min(delay if asked is None else asked, budget - waited)
                log.warning("%s answered %s; retrying in %.0fs", self.wrapped.model_name, exc.status_code, pause)
                await asyncio.sleep(pause)
                waited += pause
                delay = min(delay * 2, 60.0)

    @property
    def model_name(self) -> str:
        return f"role:{self.role}"

    @property
    def system(self) -> str:
        return "factory"


RATE_LIMITED = (429, 502, 503, 529)


def retry_after(exc: ModelHTTPError) -> float | None:
    """Seconds from a Retry-After that OpenRouter passes on in the error body (`metadata.headers`), if any."""
    body = exc.body if isinstance(exc.body, dict) else {}
    headers = (body.get("metadata") or {}).get("headers") or {}
    value = next((v for k, v in headers.items() if k.lower() == "retry-after"), None)
    try:
        return max(float(value), 0.0) if value is not None else None
    except (TypeError, ValueError):
        return None


def is_cut_off(response: ModelResponse, cap: int | None) -> bool:
    """Stopped at the output limit. Some hosts (Wafer) report `tool_call` for that, so the token count decides too."""
    return response.finish_reason == "length" or bool(cap and response.usage.output_tokens >= cap)


async def _host_cap(slug: str, response: ModelResponse) -> int | None:
    """The output cap of the host that answered, when no cap was sent."""
    host = (response.provider_details or {}).get("downstream_provider")
    limits = await c().models.limits(slug) if host else None
    return ((limits or {}).get(host) or {}).get("max_output")


async def record_model_request(role: str, response: ModelResponse, duration_ms: int | None,
                               max_output: int | None = None) -> None:
    """One `model_requests` row per response, for the Providers page. Never fails the request: a lost row only
    thins the stats. Runs inside the model-request step, so a replayed step does not record twice."""
    details = response.provider_details or {}
    try:
        workflow_id = DBOS.workflow_id
    except Exception:  # outside a workflow
        workflow_id = None
    row = {"run_id": run_id_for(workflow_id), "role": role, "model": response.model_name or "",
           "provider": details.get("downstream_provider"), "finish_reason": response.finish_reason,
           "input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens,
           "max_output": max_output, "cost": details.get("cost"), "duration_ms": duration_ms,
           "generation_id": response.provider_response_id, "created_at": response.timestamp}
    try:
        await blocking(c().storage.model_requests.insert, row, response.provider_response_id or uuid.uuid4().hex)
    except Exception:
        log.warning("could not record a model request", exc_info=True)


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, ModelHTTPError):
        return exc.status_code == 429 or exc.status_code >= 500
    return isinstance(exc, ModelAPIError) and not isinstance(exc, ModelHTTPError)


def model_step_config() -> dict[str, Any]:
    return {"retries_allowed": True, "max_attempts": 5, "interval_seconds": 2.0, "backoff_rate": 2.0,
            "should_retry": is_transient}


# ---------------------------------------------------------------- deps and supervision


@dataclass
class CodergenDeps:
    run_id: str
    node_id: str
    node_type: str
    role: str | None
    scope: str
    lock: dict[str, Any] | None
    sha: str
    entry_sha: str
    instructions: str
    counter: PauseCounter
    rounds: list[dict[str, Any]] = field(default_factory=list)
    calls: list[dict[str, Any]] = field(default_factory=list)
    changed: bool = False
    round_no: int = 0
    seq: int = 0
    judges: int = 0
    cooldowns: dict[str, dict[str, int]] = field(default_factory=dict)
    messages: list[Any] = field(default_factory=list)
    tokens: dict[str, int] = field(default_factory=lambda: {"input": 0, "output": 0, "requests": 0})
    tool_lines: list[str] = field(default_factory=list)


def _append_user_message(ctx: RunContext[CodergenDeps], request_messages: list[Any], text: str) -> None:
    last = ctx.messages[-1]
    if isinstance(last, ModelRequest):
        last.parts.append(UserPromptPart(content=text))
        if request_messages and request_messages[-1] is not last and isinstance(request_messages[-1], ModelRequest):
            request_messages[-1].parts.append(UserPromptPart(content=text))


class Supervisor(AbstractCapability[CodergenDeps]):
    """Runs Tier 0 and drain_handoffs after every tool round, in workflow context (spec Section 8.4)."""

    async def before_model_request(self, ctx: RunContext[CodergenDeps], request_context: Any) -> Any:
        d = ctx.deps
        d.messages = ctx.messages
        d.round_no += 1
        if d.round_no == 1:
            return request_context
        d.rounds.append({"index": d.round_no - 1, "calls": d.calls, "changed": d.changed})
        d.calls, d.changed = [], False
        res = await tier0_check(d.run_id, d.node_id, d.node_type, d.round_no, d.rounds[-60:], d.cooldowns,
                                d.scope, d.tokens)
        for trip in res["trips"]:
            if trip["route"] == "judge":
                # One judge per signature at a time: later trips are suppressed until its verdict lands.
                d.cooldowns[trip["signature"]] = {"until_round": 1 << 30, "severity": trip.get("severity", 1),
                                                  "inflight": 1}
                await self._start_judge(d, trip)
            elif trip["route"] == "human":
                answer = await human_pause(d.run_id, d.node_id, trip["signal"], d.counter,
                                           summary=f"{trip['signal']}: {trip.get('detail', '')}",
                                           signature=trip["signature"],
                                           watchdog_event_id=trip["watchdog_event_id"])
                self._cooldown(d, trip["signature"], trip.get("severity", 1))
                await self._apply(ctx, request_context, answer["action"], answer.get("message", ""), "human")
        handoffs = await drain_handoffs(d.run_id)
        if handoffs:
            from factory.engine.judges import acted_on

            await acted_on(d.run_id, [h["id"] for h in handoffs], d.node_id, d.round_no, "rounds")
            for h in handoffs:
                p = h["payload"]
                if p.get("signature"):
                    self._cooldown(d, p["signature"], p.get("severity", 1))
                if p.get("action") == "pause":
                    answer = await human_pause(
                        d.run_id, d.node_id, p.get("signal", "pause"), d.counter,
                        summary=p.get("summary", ""), signature=p.get("signature"),
                        watchdog_event_id=p.get("watchdog_event_id"), verdicts=p.get("verdicts"))
                    await self._apply(ctx, request_context, answer["action"], answer.get("message", ""), "human")
                else:
                    await self._apply(ctx, request_context, p.get("action", "steer"), p.get("message", ""),
                                      h.get("from_node") or "factory")
        return request_context

    async def after_model_request(self, ctx: RunContext[CodergenDeps], *, request_context: Any,
                                  response: ModelResponse) -> ModelResponse:
        d = ctx.deps
        u = response.usage
        d.tokens["input"] += int(getattr(u, "input_tokens", 0) or 0)
        d.tokens["output"] += int(getattr(u, "output_tokens", 0) or 0)
        d.tokens["requests"] += 1
        return response

    @staticmethod
    def _cooldown(d: CodergenDeps, signature: str, severity: int) -> None:
        d.cooldowns[signature] = {"until_round": d.round_no + watchdog_settings().cooldown_rounds,
                                  "severity": severity}

    @staticmethod
    async def _start_judge(d: CodergenDeps, trip: dict[str, Any]) -> None:
        from factory.engine.judges import judge_workflow

        d.judges += 1
        aux = await queue("aux")
        wid = f"{DBOS.workflow_id}:judge:{d.round_no}" + (f".{d.judges}" if d.judges > 1 else "")
        with SetWorkflowID(wid), PropagateOtelContext():
            await aux.enqueue_async(judge_workflow, d.run_id, d.node_id, trip["watchdog_event_id"],
                                    DBOS.workflow_id)

    @staticmethod
    async def _apply(ctx: RunContext[CodergenDeps], request_context: Any, action: str, message: str,
                     source: str) -> None:
        if action == "steer" and message:
            _append_user_message(ctx, request_context.messages, f"[Steering from {source}] {message}")
        elif action == "restart_node":
            raise RestartNode(message)
        elif action == "abort_run":
            raise AbortRun(message or "aborted")


# ---------------------------------------------------------------- tools


async def _call(ctx: RunContext[CodergenDeps], tool: str, args: dict[str, Any]) -> str:
    d = ctx.deps
    d.seq += 1
    args = {k: v for k, v in args.items() if v is not None}
    lock = d.lock if d.role != "author_acceptance" else None
    res = await TOOL_STEPS[tool](d.run_id, d.node_id, d.sha, args, lock, d.seq)
    d.sha = res["sha"]
    d.changed = d.changed or res["changed"]
    d.calls.append({"tool": tool, "args_hash": res["args_hash"], "paths": res["paths"],
                    "error_fp": res["error_fp"], "mutating": tool in ("write_file", "edit_file", "shell")})
    summary = args.get("path") or args.get("command") or args.get("pattern") or ""
    d.tool_lines.append(f"{tool} {str(summary)[:120]}{' (error)' if res['error_fp'] else ''}")
    return res["text"]


def register_tools(agent: Agent[CodergenDeps, Any]) -> None:
    @agent.tool
    async def read_file(ctx: RunContext[CodergenDeps], path: str, offset: int | None = None,
                        limit: int | None = None) -> str:
        """Read a file in /work. Returns line-numbered content `NNN | text`.

        Args:
            path: Path relative to /work.
            offset: 1-based line to start from.
            limit: Maximum number of lines (default 2000).
        """
        return await _call(ctx, "read_file", {"path": path, "offset": offset, "limit": limit})

    @agent.tool
    async def write_file(ctx: RunContext[CodergenDeps], path: str, content: str) -> str:
        """Create or overwrite a file in /work, creating parent directories.

        Args:
            path: Path relative to /work.
            content: The complete new file content.
        """
        return await _call(ctx, "write_file", {"path": path, "content": content})

    @agent.tool
    async def edit_file(ctx: RunContext[CodergenDeps], path: str, old_string: str, new_string: str,
                        replace_all: bool = False) -> str:
        """Replace an exact string in a file. Fails if not found, or if not unique and replace_all is false.

        Args:
            path: Path relative to /work.
            old_string: Exact text to replace.
            new_string: Replacement text.
            replace_all: Replace every occurrence.
        """
        return await _call(ctx, "edit_file", {"path": path, "old_string": old_string, "new_string": new_string,
                                              "replace_all": replace_all})

    @agent.tool
    async def shell(ctx: RunContext[CodergenDeps], command: str, timeout_ms: int | None = None,
                    description: str | None = None) -> str:
        """Run a shell command in /work inside the sandbox. Returns combined output and the exit code.

        Args:
            command: The command, run with `sh -c`.
            timeout_ms: Timeout in milliseconds (default 120000, max 600000).
            description: A short description of what the command does.
        """
        return await _call(ctx, "shell", {"command": command, "timeout_ms": timeout_ms})

    @agent.tool
    async def grep(ctx: RunContext[CodergenDeps], pattern: str, path: str | None = None,
                   glob_filter: str | None = None, case_insensitive: bool = False,
                   max_results: int | None = None) -> str:
        """Search file contents with a regular expression. Returns `path:line:text` matches.

        Args:
            pattern: Python regular expression.
            path: Directory or file to search (default: /work).
            glob_filter: Only search files matching this glob, e.g. `*.py`.
            case_insensitive: Ignore case.
            max_results: Maximum matches (default 100).
        """
        return await _call(ctx, "grep", {"pattern": pattern, "path": path, "glob_filter": glob_filter,
                                         "case_insensitive": case_insensitive or None,
                                         "max_results": max_results})

    @agent.tool
    async def glob(ctx: RunContext[CodergenDeps], pattern: str, path: str | None = None) -> str:
        """Find files by glob pattern (supports `**`), newest first.

        Args:
            pattern: Glob, e.g. `src/**/*.py`.
            path: Directory to search from (default: /work).
        """
        return await _call(ctx, "glob", {"pattern": pattern, "path": path})

    @agent.tool
    async def list_dir(ctx: RunContext[CodergenDeps], path: str | None = None) -> str:
        """List a directory's entries with type and size.

        Args:
            path: Directory relative to /work (default: /work).
        """
        return await _call(ctx, "list_dir", {"path": path})


# ---------------------------------------------------------------- agents


def _make_agent(name: str, output_type: Any) -> Agent[CodergenDeps, Any]:
    agent: Agent[CodergenDeps, Any] = Agent(
        RoleModel("codergen"), name=name, deps_type=CodergenDeps, output_type=output_type, retries=3,
        capabilities=[Supervisor(), DBOSDurability(parallel_execution_mode="sequential",
                                                   model_step_config=model_step_config())],
    )

    @agent.instructions
    def _instructions(ctx: RunContext[CodergenDeps]) -> str:
        return ctx.deps.instructions

    register_tools(agent)
    return agent


CODERGEN_AGENT = _make_agent("codergen", Outcome)
PLAN_AGENT = _make_agent("plan", PlanOutput)


# ---------------------------------------------------------------- session context (Section 8.3)


@DBOS.step()
async def build_session(run_id: str, node_id: str, sha: str, model_name: str, run_context: str) -> str:
    cont = c()
    ws = cont.workspace
    run = await blocking(cont.storage.runs.get, run_id)
    branch = ((run or {}).get("options") or {}).get("branch", "")
    files = await blocking(ws.files_at, run_id, sha)
    project = []
    for name in ("AGENTS.md", "CLAUDE.md", NOTES_FILE):
        if name in files:
            data = await blocking(ws.read_at, run_id, sha, name)
            if data:
                project.append(f"### {name}\n{data.decode(errors='replace')}")
    proj_text = "\n\n".join(project)
    if len(proj_text.encode()) > PROJECT_INSTRUCTIONS_BUDGET:
        proj_text = proj_text.encode()[:PROJECT_INSTRUCTIONS_BUDGET].decode(errors="ignore")
        proj_text += "\n[Project instructions truncated at 32KB]"
    subjects = await blocking(ws.log_subjects, run_id, sha, 10)
    changed = await blocking(ws.changed_paths, run_id, (run or {}).get("base_sha") or sha, sha)
    workdir = "/work"
    if (((run or {}).get("options") or {}).get("sandbox") or cont.config.sandbox.backend) == "none":
        # No container: /work does not exist, and shell commands run in the checkout on the host.
        workdir = (f"{ws.paths(run_id).work} (this is the \"/work\" the rules mention; shell commands run here "
                   "with the host's filesystem, and /tmp is the host's shared /tmp)")
    env = (f"Working directory: {workdir}\nBranch: {branch}\nPlatform: linux (sandbox; host {platform.system()})\n"
           f"Date: {datetime.now(UTC).date().isoformat()}\nModel: {model_name}\nNode: {node_id}")
    git = (f"Branch: {branch}\nChanged since the run's base: {len(changed)} file(s)\n"
           "Recent commits:\n" + "\n".join(f"- {s}" for s in subjects))
    overlays = ((run or {}).get("options") or {}).get("overlays") or []
    parts = [apply_overlays(BASE_INSTRUCTIONS, overlays, "base"), "## Environment\n" + env, "## Git\n" + git]
    if proj_text:
        parts.append("## Project instructions\n" + proj_text)
    if run_context:
        parts.append("## Run context\n" + run_context)
    return "\n\n".join(parts)


# ---------------------------------------------------------------- the workflow


def _provider_signal(exc: BaseException) -> str:
    if isinstance(exc, ModelHTTPError) and exc.status_code == 402:
        return "provider_credit"
    return "provider_unavailable"


@DBOS.workflow()
async def codergen_workflow(run_id: str, node_id: str, visit: int, params: dict[str, Any]) -> dict[str, Any]:
    """params: role, node_type, prompt, entry_sha, lock, scope, run_context, steering, model_overrides."""
    cont = c()
    role = params.get("role")
    overrides = params.get("model_overrides") or {}
    # Pin this node's stage model (plan, author_acceptance, implement) as the `codergen` model for its agent.
    model_name = cont.models.model_name(role or "codergen", overrides)
    _overrides.set({**overrides, "codergen": model_name})
    instructions = await build_session(run_id, node_id, params["entry_sha"], model_name,
                                       params.get("run_context", ""))
    agent = PLAN_AGENT if role == "plan" else CODERGEN_AGENT
    counter = PauseCounter()

    def fresh_deps() -> CodergenDeps:
        return CodergenDeps(
            run_id=run_id, node_id=node_id, node_type=params.get("node_type", "codergen"), role=role,
            scope=params.get("scope", "global"), lock=params.get("lock"), sha=params["entry_sha"],
            entry_sha=params["entry_sha"], instructions=instructions, counter=counter)

    deps = fresh_deps()
    prompt = _compose_prompt(params.get("prompt", ""), params.get("steering", []))
    history: list[Any] | None = None
    resume: str | None = None  # a user message to add when resuming from history
    restarts = 0
    misbehaved = 0
    tokens = {"input": 0, "output": 0, "requests": 0}

    def add_tokens() -> None:
        for k in tokens:
            tokens[k] += deps.tokens.get(k, 0)

    while True:
        try:
            if history is None:
                result = await _until_stopped(run_id, agent.run(prompt, deps=deps, usage_limits=NO_LIMITS))
            else:
                result = await _until_stopped(run_id, agent.run(resume, deps=deps, message_history=history,
                                                                usage_limits=NO_LIMITS))
            break
        except RestartNode as exc:
            restarts += 1
            add_tokens()
            await record_event(run_id, node_id, "restart_node", {"message": str(exc), "restarts": restarts})
            deps = fresh_deps()
            history = None
            prompt = _compose_prompt(params.get("prompt", ""),
                                     list(params.get("steering", [])) + ([str(exc)] if str(exc) else []))
        except AbortRun as exc:
            add_tokens()
            return {"aborted": True, "reason": str(exc), "sha": deps.sha, "tokens": tokens, "restarts": restarts,
                    "tool_lines": deps.tool_lines}
        except (ModelHTTPError, ModelAPIError, DBOSMaxStepRetriesExceeded) as exc:
            signal = _provider_signal(exc)
            ev = await record_trip(run_id, node_id, signal, signal, 1, {"error": str(exc)[:2000]})
            answer = await human_pause(run_id, node_id, signal, counter, summary=str(exc)[:500],
                                       signature=signal, watchdog_event_id=ev)
            if answer["action"] == "abort_run":
                add_tokens()
                return {"aborted": True, "reason": answer.get("message") or signal, "sha": deps.sha,
                        "tokens": tokens, "restarts": restarts, "tool_lines": deps.tool_lines}
            history, resume = list(deps.messages), None
        except UnexpectedModelBehavior as exc:
            # Usually a reply in plain text where the outcome tool call belongs. Failing the run would throw the
            # session's work away, so remind the model once, then ask a human.
            misbehaved += 1
            resume = OUTPUT_REMINDER.format(error=exc)
            if misbehaved == 1:
                await record_event(run_id, node_id, "model_output_retry", {"error": str(exc)[:2000]})
            else:
                summary = (f"The model misbehaved again after a reminder: {exc}. Its changes so far are kept. "
                           "Continue reminds it once more; Steer adds your message.")[:500]
                ev = await record_trip(run_id, node_id, "model_output", "model_output", 1, {"error": str(exc)[:2000]})
                answer = await human_pause(run_id, node_id, "model_output", counter, summary=summary,
                                           signature="model_output", watchdog_event_id=ev)
                if answer["action"] == "abort_run":
                    add_tokens()
                    return {"aborted": True, "reason": answer.get("message") or f"the model misbehaved: {exc}",
                            "sha": deps.sha, "tokens": tokens, "restarts": restarts, "tool_lines": deps.tool_lines}
                if answer.get("message"):
                    resume += f"\n\n[Steering from a human] {answer['message']}"
            history = list(deps.messages)
    add_tokens()
    output = result.output
    return {"output": output.model_dump(mode="json"), "sha": deps.sha, "tokens": tokens, "restarts": restarts,
            "tool_lines": deps.tool_lines, "kind": "plan" if role == "plan" else "outcome"}


OUTPUT_REMINDER = (
    "Your session stopped because of an error: {error}. Your changes so far are kept. Carry on with the task, and "
    "when you are done, call the `final_result` tool with your outcome: a reply in plain text is not accepted.")


def _compose_prompt(prompt: str, steering: list[str]) -> str:
    if not steering:
        return prompt
    notes = "\n".join(f"- {s}" for s in steering if s)
    return f"{prompt}\n\n## Guidance from supervision\n{notes}"


def outcome_from(result: dict[str, Any]) -> Outcome:
    if result.get("aborted"):
        return Outcome(status=StageStatus.FAIL, failure_reason=result.get("reason"), notes="aborted")
    if result.get("kind") == "plan":
        return Outcome.success("plan complete")
    return Outcome.model_validate(result["output"])


__all__ = [
    "CODERGEN_AGENT",
    "PLAN_AGENT",
    "AbortRun",
    "RestartNode",
    "codergen_workflow",
    "deliver_handoff",
    "jsonable",
    "outcome_from",
    "step_key",
]
