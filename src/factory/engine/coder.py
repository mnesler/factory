"""The `coder` node: the `codergen_workflow` contract served by an off-the-shelf agent (`[coder] engine`).

The agent runs the whole node inside the run's sandbox and returns a structured result. This module restores the work
tree, hands the agent the node's prompt, and takes one snapshot afterwards. Tier 0, judges, steering and mid-run human
pauses are left out on purpose: they belong to Factory's own loop, and this one is the stable baseline to compare it
with. A crash mid-node re-runs the node from its entry snapshot.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from dbos import DBOS
from pydantic import BaseModel, ValidationError

from factory.config import parse_duration
from factory.domain.issue import PlanOutput
from factory.domain.outcome import Outcome
from factory.engine.codergen import _compose_prompt, build_session
from factory.engine.runtime import blocking, c
from factory.engine.steps import jsonable, record_event, sandbox_for, sandbox_spec, step_key
from factory.ports.coder import CoderRequest, CoderTool

log = logging.getLogger("factory.coder")

def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """The JSON Schema with every `$ref` replaced by its definition and the cosmetic `title`s dropped."""
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: walk(v) for k, v in node.items() if k not in ("$defs", "title")}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


def problems_with(kind: type[BaseModel], obj: dict[str, Any]) -> str | None:
    """What is wrong with `obj` as a `kind`, short enough to tell the agent, or None if it is valid."""
    try:
        kind.model_validate(obj)
    except ValidationError as exc:
        return "; ".join(f"{'.'.join(str(p) for p in e['loc']) or 'reply'}: {e['msg']}" for e in exc.errors()[:5])
    return None


def deny_paths(lock: dict[str, Any] | None) -> tuple[str, ...]:
    if not lock:
        return ()
    return tuple(dict.fromkeys([*lock.get("paths", []), *lock.get("test_config", [])]))


def tool_line(t: CoderTool) -> str:
    args = t.args
    summary = args.get("filePath") or args.get("path") or args.get("command") or args.get("pattern") or ""
    return f"{t.tool} {str(summary)[:120]}{' (error)' if t.error else ''}"


def run_engine(run: dict[str, Any] | None, cfg: Any) -> str:
    """The coder engine of a run: its own choice, else `[coder] engine`."""
    return ((run or {}).get("options") or {}).get("coder") or cfg.coder.engine


@DBOS.step()
async def run_coder(run_id: str, node_id: str, params: dict[str, Any], model: str, instructions: str) -> dict[str, Any]:
    cont = c()
    cfg = cont.config
    run = jsonable(await blocking(cont.storage.runs.get, run_id))
    engine = run_engine(run, cfg)
    coder = cont.coders[engine]
    backend = sandbox_for(run).name
    if coder.needs_container and backend != "container":
        raise RuntimeError(f"coder engine {engine!r} needs the container sandbox, but this run uses "
                           f"{backend!r}: set [sandbox] backend = \"container\"")
    ws = cont.workspace
    entry_sha = params["entry_sha"]
    await blocking(ws.restore, run_id, entry_sha, cfg.sandbox.clean_exclude)  # re-running a node starts clean
    plan = params.get("role") == "plan"
    kind = PlanOutput if plan else Outcome
    req = CoderRequest(
        run_id=run_id, node_id=node_id, model=model, instructions=instructions,
        prompt=_compose_prompt(params.get("prompt", ""), params.get("steering", [])),
        schema=inline_refs(kind.model_json_schema()), sandbox=sandbox_spec(run),
        check=lambda obj: problems_with(kind, obj),
        deny_edit=deny_paths(params.get("lock")), routing=cfg.models.routing_for(model),
        prices=cfg.coder.price_of(model),
        timeout_s=parse_duration(cfg.coder.timeout),
        max_output_tokens=cfg.coder.max_response_tokens)
    seq = 0
    base_key = step_key()

    async def on_tool(t: CoderTool) -> None:
        nonlocal seq
        seq += 1
        payload = {"tool": t.tool, "args": t.args, "output": t.output[:20_000], "blob": None, "sha": entry_sha,
                   "base_sha": entry_sha, "error": t.error, "exit_code": None, "duration_ms": t.duration_ms,
                   "seq": seq}
        await blocking(cont.storage.events.append, run_id, node_id, "tool_call", jsonable(payload),
                       f"{base_key}:{seq}")

    res = await coder.run(req, on_tool)
    sha = await blocking(ws.snapshot, run_id, entry_sha, f"{node_id}:coder")
    out: dict[str, Any] = {"sha": sha, "tokens": res.tokens, "restarts": 0, "kind": "plan" if plan else "outcome",
                           "tool_lines": [tool_line(t) for t in res.tools]}
    if res.tokens.get("requests"):
        # One row for the node, so the run's cost and the Providers page include it (the agent's own requests are not
        # visible one by one).
        await blocking(cont.storage.model_requests.insert, {
            "run_id": run_id, "role": node_id, "model": model, "provider": coder.name,
            "finish_reason": "agent",  # a whole node, not one response: kept out of the cut-off statistics
            "input_tokens": res.tokens["input"], "output_tokens": res.tokens["output"], "cost": res.cost,
            "max_output": None, "duration_ms": None, "generation_id": None, "created_at": datetime.now(UTC)},
            f"{base_key}:usage")
    await record_event(run_id, node_id, "coder_usage", {"engine": coder.name, "model": model, "cost": res.cost,
                                                        "tokens": res.tokens, "error": res.error,
                                                        "attempts": [asdict(a) for a in res.attempts]})
    if res.aborted:
        return {**out, "aborted": True, "reason": res.error or "aborted"}
    try:
        if res.output is None:
            raise ValueError(res.error or "the agent returned no result")
        out["output"] = kind.model_validate(res.output).model_dump(mode="json")
    except (ValueError, ValidationError) as exc:
        # A failed outcome, not an abort: the router's own edges decide what follows, as for a misbehaving model.
        failed = Outcome.fail(f"the agent did not return a valid result: {exc}"[:2000])
        out.update(output=failed.model_dump(mode="json"), kind="outcome")
    return out


@DBOS.workflow()
async def coder_workflow(run_id: str, node_id: str, visit: int, params: dict[str, Any]) -> dict[str, Any]:
    """Same arguments and result as `codergen_workflow` (params: role, prompt, entry_sha, lock, run_context, ...)."""
    model = c().models.model_name(params.get("role") or "codergen", params.get("model_overrides") or {})
    instructions = await build_session(run_id, node_id, params["entry_sha"], model, params.get("run_context", ""))
    return await run_coder(run_id, node_id, params, model, instructions)


__all__ = ["coder_workflow", "inline_refs"]
