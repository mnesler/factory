"""Service operations behind the daemon's HTTP API. The CLI and web UI call these through REST."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import subprocess
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dbos import DBOS, SetWorkflowID
from pydantic_ai.messages import ModelResponse

from factory.config import SETTINGS_FILE, base_slug
from factory.domain.postmortem import overlay_snapshot
from factory.domain.watchdog import allowed_actions
from factory.engine import inbox, runtime
from factory.engine.router import run_workflow
from factory.engine.runtime import blocking, c
from factory.engine.steps import sandbox_for
from factory.ports.models import CODERGEN_STAGES, STAGES


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now() -> datetime:
    return datetime.now(UTC)


def new_run_id() -> str:
    return f"r-{_now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=env)


def repo_scope(repo: Path | None, run_id: str) -> str:
    if repo is None:
        return f"project:{run_id}"
    proc = _git(["rev-list", "--max-parents=0", "HEAD"], repo)
    roots = sorted(proc.stdout.split()) if proc.returncode == 0 else []
    if not roots:
        return f"project:{run_id}"
    return "project:" + hashlib.sha256(roots[0].encode()).hexdigest()[:16]


def round_cap_for(labels: list[str]) -> int:
    rounds = c().config.rounds
    if "complexity:simple" in labels:
        return rounds.simple
    if "complexity:complex" in labels:
        return rounds.complex
    return rounds.default


# ---------------------------------------------------------------- runs


def create_repo(name: str) -> Path:
    base = Path(c().config.repos.new_repo_dir).expanduser()
    path = Path(name).expanduser() if ("/" in name or name.startswith("~")) else base / name
    if path.exists() and any(path.iterdir()):
        raise ServiceError(f"{path} already exists and is not empty")
    path.mkdir(parents=True, exist_ok=True)
    _git(["init", "-q", "-b", "main"], path)
    proc = _git(["-c", "user.name=Factory", "-c", "user.email=factory@localhost", "commit", "-q",
                 "--allow-empty", "-m", "Initial commit"], path)
    if proc.returncode != 0:
        raise ServiceError(f"could not create {path}: {proc.stderr}")
    return path


def list_repos() -> list[dict[str, Any]]:
    cfg = c().config.repos
    found: list[dict[str, Any]] = []
    for root in cfg.roots:
        base = Path(root).expanduser()
        if not base.is_dir():
            continue
        stack = [(base, 0)]
        while stack:
            d, depth = stack.pop()
            if (d / ".git").exists():
                found.append({"path": str(d), "name": d.name})
                continue
            if depth >= cfg.depth:
                continue
            try:
                for child in sorted(d.iterdir()):
                    if child.is_dir() and not child.name.startswith("."):
                        stack.append((child, depth + 1))
            except OSError:
                continue
    return sorted(found, key=lambda r: r["path"])


def validate_run_id(run_id: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9._+@-]{1,200}", run_id):
        raise ServiceError("run IDs may contain letters, digits and . _ + @ - only")
    if set(run_id) == {"."}:
        raise ServiceError("a run ID cannot be made only of dots")


async def start_run(req: dict[str, Any]) -> dict[str, Any]:
    cont = c()
    if req.get("issue"):
        from factory.engine.forge_service import queue_issue

        return await queue_issue(req["issue"], source="cli")
    goal = (req.get("goal") or "").strip()
    if not goal:
        raise ServiceError("a goal is required")
    run_id = req.get("run_id") or new_run_id()
    validate_run_id(run_id)
    existing = await blocking(cont.storage.runs.get, run_id)
    if existing:
        await _ensure_started(run_id, existing["workflow_id"])
        return {"run_id": run_id, "created": False}
    graph = req.get("graph") or "default"
    from factory.domain.graph import graph_names

    if graph not in graph_names():
        raise ServiceError(f"unknown graph {graph!r}; known: {', '.join(graph_names())}")
    sandbox = req.get("sandbox") or cont.config.sandbox.backend
    if sandbox not in cont.sandboxes:
        raise ServiceError(f"unknown sandbox {sandbox!r}")
    greenfield = bool(req.get("greenfield"))
    repo: Path | None = None
    notice = ""
    if req.get("new_repo"):
        repo = await blocking(create_repo, req["new_repo"])
        greenfield = True
    elif not greenfield:
        repo = Path(req.get("repo") or ".").expanduser().resolve()
        if _git(["rev-parse", "--is-inside-work-tree"], repo).returncode != 0:
            raise ServiceError(f"{repo} is not a git repository (use --greenfield or --new-repo)")
        top = _git(["rev-parse", "--show-toplevel"], repo).stdout.strip()
        repo = Path(top)
        if _git(["status", "--porcelain"], repo).stdout.strip():
            notice = "The repo has uncommitted changes; the run uses committed state (HEAD) only."
    start_branch = ""
    if repo is not None:
        start_branch = _git(["rev-parse", "--abbrev-ref", "HEAD"], repo).stdout.strip()
    models = {k: v.strip() for k, v in (req.get("models") or {}).items() if v and v.strip()}
    if unknown := sorted(set(models) - set(STAGES)):
        raise ServiceError(f"unknown model stage(s) {', '.join(unknown)}; choose from {', '.join(STAGES)}")
    if suite := (req.get("suite") or "").strip():
        suites = cont.config.models.suites
        if suite not in suites:
            raise ServiceError(f"unknown model suite {suite!r}; choose from {', '.join(suites)}")
        # Stored as the run's overrides, so the run keeps its lineup if config changes; per-stage choices win.
        models = {**{k: v for k, v in suites[suite].items() if k in STAGES}, **models}
    coder = req.get("coder") or cont.config.coder.engine
    if coder != "factory" and coder not in cont.coders:
        raise ServiceError(f"unknown coder engine {coder!r}; choose from factory, {', '.join(cont.coders)}")
    options = {
        "approve_plan": bool(req.get("approve_plan")), "sandbox": sandbox, "suite": suite, "coder": coder,
        "greenfield": greenfield and not req.get("new_repo"),
        "branch": f"factory/{run_id}", "start_branch": start_branch, "acceptance_key": run_id,
        "scope": repo_scope(repo if not (greenfield and not req.get("new_repo")) else None, run_id),
        "overlays": overlay_snapshot(await blocking(cont.storage.overlays.list, "active")),
    }
    row = {
        "id": run_id, "mode": "standalone", "goal": goal, "graph_name": graph, "status": "queued", "models": models,
        "repo_path": str(repo) if repo else None, "round": 0, "round_cap": cont.config.rounds.default,
        "created_at": _now(), "workflow_id": run_id, "options": options, "tokens": {},
        "app_version": runtime.APP_VERSION,
    }
    await blocking(cont.storage.runs.create, row, f"run:{run_id}")
    await _ensure_started(run_id, run_id)
    return {"run_id": run_id, "created": True, "notice": notice,
            "warning": "sandbox=none: tools run directly on this machine" if sandbox == "none" else ""}


async def _ensure_started(run_id: str, workflow_id: str) -> None:
    with SetWorkflowID(workflow_id):
        await DBOS.start_workflow_async(run_workflow, run_id)


async def waiting_for_worker() -> dict[str, str]:
    """Runs whose next coding session is queued behind `daemon.concurrency` busy ones: workflow id -> waiting node."""
    if not runtime.is_launched():
        return {}
    wfs = await DBOS.list_queued_workflows_async(queue_name="work", status="ENQUEUED", load_input=False,
                                                 load_output=False)
    out = {}
    for w in wfs:
        base, node, _ = w.workflow_id.rsplit("/", 2)  # {wf_base}/{node}/{visit}
        out[base] = node
    return out


def with_waiting(run: dict[str, Any], waiting: dict[str, str]) -> dict[str, Any]:
    return {**run, "waiting_for_worker": waiting.get(run.get("workflow_id") or run["id"])}


async def costs_for(runs: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Per run: `cost` (USD of its model requests) and, for a forge run, `story_cost` over all attempts at its issue."""
    cont = c()
    by_run = await blocking(cont.storage.model_requests.cost_by_run)
    forge = await blocking(cont.storage.forge_runs.list)
    story = {(f["repo"], f["issue_number"]): 0.0 for f in forge}
    for f in forge:
        story[(f["repo"], f["issue_number"])] += by_run.get(f["run_id"], 0.0)
    out: dict[str, dict[str, float]] = {}
    for f in forge:
        out[f["run_id"]] = {"story_cost": story[(f["repo"], f["issue_number"])]}
    for r in runs:
        out[r["id"]] = {**out.get(r["id"], {}), "cost": by_run.get(r["id"], 0.0)}
    return out


async def get_run(run_id: str) -> dict[str, Any]:
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run is None:
        raise ServiceError(f"no run {run_id!r}", 404)
    run = {**with_waiting(run, await waiting_for_worker()), **(await costs_for([run])).get(run_id, {})}
    events = await blocking(cont.storage.events.list, run_id, 0, 100000,
                            ["node_started", "node_outcome"])
    nodes: dict[str, dict[str, Any]] = {}
    for e in events:
        n = nodes.setdefault(e["node_id"], {"id": e["node_id"], "status": "pending", "visits": 0})
        if e["kind"] == "node_started":
            n["status"] = "running"
            n["visits"] = e["payload"].get("visit", n["visits"] + 1)
            n["type"] = e["payload"].get("type")
        else:
            n["status"] = e["payload"]["outcome"]["status"].lower()
            n["notes"] = e["payload"]["outcome"].get("notes", "")
    from factory.domain.graph import get_graph

    try:
        approve = bool((run.get("options") or {}).get("approve_plan"))
        graph = get_graph(run["graph_name"], approve_plan=approve).to_dict()
    except Exception:
        graph = None
    forge = await blocking(cont.storage.forge_runs.get, run_id)
    return {"run": run, "nodes": list(nodes.values()), "graph": graph, "forge": forge,
            "models": model_stages(run.get("models"))}


STAGE_LABELS = {
    "plan": "Plan", "author_acceptance": "Tests (AuthorAcceptance)", "implement": "Implement",
    "codergen": "All coding stages", "review": "Review", "tier1": "Judge, tier 1", "tier2": "Judge, tier 2",
}


def model_stages(overrides: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Each stage with its configured default and the model a run with `overrides` uses for it."""
    models, o = c().models, overrides or {}
    return [{"id": s, "label": STAGE_LABELS[s], "default": models.model_name(s), "model": models.model_name(s, o),
             "overridden": bool(o.get(s) or (s in CODERGEN_STAGES and o.get("codergen")))} for s in STAGES]


def configured_models() -> list[str]:
    """Every model a stage or suite names, without date pins, in config order."""
    cfg = c().config.models
    slugs = [cfg.slug(r) for r in (*STAGES, "triage", "postmortem")]
    slugs += [s for lineup in cfg.suites.values() for s in lineup.values()]
    return list(dict.fromkeys(base_slug(s) for s in slugs if s))


async def model_limits(slugs: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Token limits per model (date pin ignored), from OpenRouter: per host, and the context window and output cap
    range over the hosts requests can go to (not blocked; pinned, if the model has pins). Models OpenRouter could not
    tell us about are left out."""
    models = c().config.models
    bases = list(dict.fromkeys(base_slug(s) for s in (configured_models() if slugs is None else slugs) if s))
    out: dict[str, dict[str, Any]] = {}
    for base, hosts in zip(bases, await asyncio.gather(*(c().models.limits(b) for b in bases)), strict=True):
        if not hosts:
            continue
        blocked, pinned = models.blocked_providers, models.pinned_for(base)
        rows = [{"provider": h, **v, "blocked_by": _blocked_for(blocked, base, h), "pinned": h in pinned}
                for h, v in hosts.items()]
        usable = [r for r in rows if not r["blocked_by"] and (r["pinned"] or not pinned)] or rows
        ctx = [r["context"] for r in usable if r["context"]]
        cap = [r["max_output"] for r in usable if r["max_output"]]
        out[base] = {"context": max(ctx, default=None), "max_output_min": min(cap, default=None),
                     "max_output": max(cap, default=None), "hosts": sorted(rows, key=lambda r: r["provider"].lower())}
    return out


def model_suites() -> list[dict[str, Any]]:
    """The configured model suites; `default` marks the one `[models] suite` applies to every run."""
    models = c().config.models
    return [{"id": name, "models": lineup, "default": name == models.suite} for name, lineup in models.suites.items()]


async def set_default_suite(suite: str) -> list[dict[str, Any]]:
    """Make `suite` the default for every run ("" clears it) and remember it in settings.toml.

    It applies to model calls from now on, including those of running runs that did not pick a suite.
    """
    cfg = c().config
    if suite and suite not in cfg.models.suites:
        raise ServiceError(f"unknown model suite {suite!r}; choose from {', '.join(cfg.models.suites)}")
    _save_setting("models", "suite", suite)
    cfg.models.suite = suite
    return model_suites()


def _save_setting(section: str, key: str, value: Any) -> None:
    """Set one value in settings.toml (the UI's overlay on config.toml), written atomically."""
    path = c().config.home / SETTINGS_FILE
    settings = tomllib.loads(path.read_text()) if path.exists() else {}
    settings.setdefault(section, {})[key] = value
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(f"[{section}]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items()) + "\n"
                           for section, values in settings.items()))
    tmp.replace(path)


# ---------------------------------------------------------------- providers


def _blocked_for(blocked: list[str], model: str, provider: str | None) -> str | None:
    """The block-list entry that keeps `provider` from serving `model`, if any."""
    if provider is None:
        return None
    return next((b for b in blocked if b in (provider, f"{base_slug(model)}@{provider}")), None)


async def provider_stats(days: int | None = None) -> dict[str, Any]:
    """Model responses per model and OpenRouter host, with the share cut off at the output limit, and the block list."""
    models = c().config.models
    since = datetime.now(UTC) - timedelta(days=days) if days else None
    rows = await blocking(c().storage.model_requests.stats, since)
    limits = await model_limits([r["model"] for r in rows])
    out = []
    for r in rows:
        n = r["requests"] or 0
        hosts = limits.get(base_slug(r["model"]), {}).get("hosts", [])
        host = next((h for h in hosts if h["provider"] == r["provider"]), {})
        pinned = models.pinned_for(r["model"])
        out.append({**r, "model": base_slug(r["model"]), "truncated_rate": (r["truncated"] or 0) / n if n else 0.0,
                    "blocked_by": _blocked_for(models.blocked_providers, r["model"], r["provider"]),
                    "pinned": r["provider"] in pinned, "unpinned": bool(pinned) and r["provider"] not in pinned,
                    "context": host.get("context"), "max_output": host.get("max_output")})
    return {"rows": out, "blocked": list(models.blocked_providers), "pinned": list(models.pinned_providers),
            "max_output": models.max_output}


async def set_provider_blocked(provider: str, model: str = "", blocked: bool = True) -> dict[str, Any]:
    """Block or unblock an OpenRouter host, for one model (`model`, date pin ignored) or every model (`model` empty).
    Saved in settings.toml and applied to model requests from now on, in running runs too."""
    provider = provider.strip()
    if not provider or "@" in provider:
        raise ServiceError("provider must be a host name such as CoreWeave")
    entry = f"{base_slug(model.strip())}@{provider}" if model.strip() else provider
    models = c().config.models
    current = list(models.blocked_providers)
    updated = [*current, entry] if blocked and entry not in current else [b for b in current if b != entry or blocked]
    _save_setting("models", "blocked_providers", updated)
    models.blocked_providers = updated
    return await provider_stats()


async def set_provider_pinned(provider: str, model: str, pinned: bool = True) -> dict[str, Any]:
    """Pin or unpin an OpenRouter host for a model (date pin ignored). Once a model has pins only those hosts serve
    it. Saved in settings.toml and applied to model requests from now on, in running runs too."""
    provider, model = provider.strip(), base_slug(model.strip())
    if not provider or "@" in provider or not model:
        raise ServiceError("pin a host name such as Inceptron, for one model")
    entry = f"{model}@{provider}"
    models = c().config.models
    current = list(models.pinned_providers)
    updated = [*current, entry] if pinned and entry not in current else [p for p in current if p != entry or pinned]
    _save_setting("models", "pinned_providers", updated)
    models.pinned_providers = updated
    return await provider_stats()


async def backfill_model_requests() -> int:
    """Record model responses from runs that finished before `model_requests` existed, read from DBOS's saved step
    outputs. Safe to repeat: rows are keyed by OpenRouter's generation ID. Returns how many rows were added."""
    return await blocking(_backfill_model_requests)


def _backfill_model_requests() -> int:
    import base64
    import pickle

    from factory.ports.storage import Inserted
    from factory.telemetry import run_id_for

    storage = c().storage
    added = 0
    for workflow_id, function_name, output in storage.saved_model_responses():
        try:
            response = pickle.loads(base64.b64decode(output))  # Factory's own DBOS records
        except Exception:
            continue
        if not isinstance(response, ModelResponse) or not response.provider_response_id:
            continue
        details = response.provider_details or {}
        row = {"run_id": run_id_for(workflow_id), "role": function_name.split("__", 1)[0],
               "model": response.model_name or "", "provider": details.get("downstream_provider"),
               "finish_reason": response.finish_reason, "input_tokens": response.usage.input_tokens,
               "output_tokens": response.usage.output_tokens, "cost": details.get("cost"), "duration_ms": None,
               "generation_id": response.provider_response_id, "created_at": response.timestamp}
        added += isinstance(storage.model_requests.insert(row, response.provider_response_id), Inserted)
    return added


async def list_runs(limit: int = 200) -> list[dict[str, Any]]:
    """Runs, newest first; `applied` marks standalone runs whose change was delivered with `apply`."""
    cont = c()
    rows = await blocking(cont.storage.runs.list, limit)
    applied = {e["run_id"] for e in await blocking(cont.storage.events.list, None, 0, 100000, ["applied"])}
    waiting = await waiting_for_worker()
    costs = await costs_for(rows)
    return [{**with_waiting(r, waiting), **costs.get(r["id"], {}), "applied": r["id"] in applied} for r in rows]


async def steer(run_id: str, message: str, node: str | None = None, request_id: str | None = None) -> dict[str, Any]:
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run is None:
        raise ServiceError(f"no run {run_id!r}", 404)
    if run["status"] in ("succeeded", "failed", "stopped"):
        raise ServiceError(f"run {run_id} has finished ({run['status']})", 409)
    res = await blocking(cont.storage.handoffs.insert, {
        "run_id": run_id, "from_node": "human", "to_node": node or run.get("current_node"), "kind": "steer",
        "payload": {"action": "steer", "message": message},
    }, f"steer:{request_id or secrets.token_hex(8)}")
    return {"handoff_id": res.id}


async def resume(run_id: str, action: str, message: str = "", pause_id: str | None = None, user: str = "",
                 request_id: str | None = None) -> dict[str, Any]:
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run is None:
        raise ServiceError(f"no run {run_id!r}", 404)
    pause = run.get("pause") or {}
    if pause.get("kind") != "human":
        raise ServiceError(f"run {run_id} is not paused on a human", 409)
    if pause_id and pause_id != pause["pause_id"]:
        raise ServiceError(f"pause {pause_id} is not the run's current open pause ({pause['pause_id']})", 409)
    actions = pause.get("actions") or allowed_actions(pause.get("signal", ""))
    if action not in actions:
        raise ServiceError(f"action {action!r} is not allowed for {pause.get('signal')}; allowed: {', '.join(actions)}")
    if action in ("steer",) and not message:
        raise ServiceError("steer needs a message")
    msg = inbox.message("human_answer", action, pause_id=pause["pause_id"],
                        payload={"message": message, "user": user, "request_id": request_id})
    await inbox.send(pause["workflow_id"], msg)
    return {"sent": True, "pause_id": pause["pause_id"], "action": action}


async def stop(run_id: str, reason: str = "stopped by user", request_id: str | None = None) -> dict[str, Any]:
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run is None:
        raise ServiceError(f"no run {run_id!r}", 404)
    if run["status"] in ("succeeded", "failed", "stopped"):
        return {"stopped": False, "status": run["status"]}
    rid = request_id or secrets.token_hex(8)
    await blocking(cont.storage.handoffs.insert, {
        "run_id": run_id, "from_node": "human", "to_node": run.get("current_node"), "kind": "control",
        "payload": {"action": "abort_run", "message": reason},
    }, f"stop:{rid}")
    # A stop used to wait for the running command, which can be a whole test suite, to finish on its own.
    with contextlib.suppress(Exception):
        sandbox_for(run).interrupt(run_id)
    pause = run.get("pause") or {}
    if pause.get("workflow_id"):
        await inbox.send(pause["workflow_id"], inbox.message("control", "abort_run",
                                                              payload={"message": reason, "request_id": rid}))
    return {"stopped": True}


# ---------------------------------------------------------------- the run's changes as git history


def editor_url_template() -> str:
    cfg = c().config.ui.editor_url
    if cfg:
        return cfg
    distro = os.environ.get("WSL_DISTRO_NAME")
    return f"vscode://vscode-remote/wsl+{distro}{{path}}:{{line}}" if distro else "vscode://file{path}:{line}"


async def git_view(run_id: str, limit: int = 200) -> dict[str, Any]:
    """The run's snapshot commits since its base, newest first, and the files changed overall."""
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run is None:
        raise ServiceError(f"no run {run_id!r}", 404)
    ws = cont.workspace
    view: dict[str, Any] = {
        "base": run.get("base_sha"), "head": run.get("head_sha"), "lock": run.get("lock_sha"),
        "work_dir": None, "repo_path": run.get("repo_path"), "editor_url": editor_url_template(),
        "commits": [], "files": [], "truncated": False,
    }
    if not view["base"] or not ws.exists(run_id):
        return view
    view["work_dir"] = str(ws.paths(run_id).work)
    view["head"] = await blocking(ws.head, run_id) or view["head"] or view["base"]
    commits = await blocking(ws.log, run_id, view["base"], view["head"], limit + 1)
    view["truncated"] = len(commits) > limit
    view["commits"] = commits[:limit]
    view["files"] = await blocking(ws.diff_stat, run_id, view["base"], view["head"])
    return view


# ---------------------------------------------------------------- apply (standalone delivery)


async def apply(run_id: str, merge: bool = False, patch: str | None = None,
                new_repo: str | None = None) -> dict[str, Any]:
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run is None:
        raise ServiceError(f"no run {run_id!r}", 404)
    if run["mode"] != "standalone":
        raise ServiceError("factory apply is for standalone runs; forge runs deliver through their PR")
    head, base = run.get("head_sha"), run.get("base_sha")
    if not head or not base:
        raise ServiceError("the run has no result yet")
    if run["status"] != "succeeded":
        raise ServiceError(f"the run has not succeeded (status {run['status']})", 409)
    ws = cont.workspace
    if patch:
        text = await blocking(ws.export_patch, run_id, base, head)
        Path(patch).expanduser().write_text(text)
        return await _applied(run_id, {"patch": str(Path(patch).expanduser()), "bytes": len(text)})
    branch = f"factory/{run_id}"
    if new_repo:
        target = await blocking(create_repo, new_repo)
        await blocking(ws.export_to_repo, run_id, head, target, branch)
        _git(["checkout", "-q", "-B", "main", branch], target)
        return await _applied(run_id, {"repo": str(target), "branch": "main", "sha": head})
    if merge:
        repo = Path(run["repo_path"] or "")
        if not run.get("repo_path") or not (repo / ".git").exists():
            raise ServiceError("the run has no local repository to merge into; use --patch or --new-repo")
        if _git(["status", "--porcelain"], repo).stdout.strip():
            raise ServiceError(f"{repo} has uncommitted changes; commit or stash them first", 409)
        await blocking(ws.export_to_repo, run_id, head, repo, branch)
        start = (run.get("options") or {}).get("start_branch") or "HEAD"
        if start != "HEAD" and _git(["rev-parse", "--abbrev-ref", "HEAD"], repo).stdout.strip() != start:
            co = _git(["checkout", "-q", start], repo)
            if co.returncode != 0:
                raise ServiceError(f"could not check out {start}: {co.stderr}")
        mr = _git(["-c", "user.name=Factory", "-c", "user.email=factory@localhost", "merge", "--no-edit", branch], repo)
        if mr.returncode != 0:
            _git(["merge", "--abort"], repo)
            raise ServiceError(f"merge failed: {mr.stdout}{mr.stderr}", 409)
        return await _applied(run_id, {"repo": str(repo), "branch": start, "merged": branch, "sha": head})
    raise ServiceError("choose one of --merge, --patch FILE or --new-repo NAME")


async def _applied(run_id: str, result: dict[str, Any]) -> dict[str, Any]:
    """Record the delivery so the run view can show it; every apply is its own event."""
    await blocking(c().storage.events.append, run_id, None, "applied", result, f"applied:{secrets.token_hex(8)}")
    return result


# ---------------------------------------------------------------- upgrades (Section 5.6)


async def pending_upgrades() -> list[dict[str, Any]]:
    wfs = await DBOS.list_workflows_async(status=["PENDING", "ENQUEUED"], name="run_workflow", load_input=True,
                                          load_output=False)
    out = []
    for w in wfs:
        if w.app_version and w.app_version != runtime.APP_VERSION:
            run_id = (w.input or {}).get("args", [None])[0] if isinstance(w.input, dict) else None
            out.append({"workflow_id": w.workflow_id, "app_version": w.app_version, "run_id": run_id or w.workflow_id})
    return out


async def upgrade_runs(dry_run: bool = False) -> list[dict[str, Any]]:
    cont = c()
    results = []
    for p in await pending_upgrades():
        run_id = p["run_id"]
        run = await blocking(cont.storage.runs.get, run_id)
        if run is None:
            continue
        starts = await blocking(cont.storage.events.list, run_id, 0, 100000, ["node_started"])
        last = starts[-1] if starts else None
        item = {**p, "node": last["node_id"] if last else None}
        if dry_run:
            results.append(item)
            continue
        new_id = f"{run_id}@{runtime.APP_VERSION}"
        options = dict(run.get("options") or {})
        if last:
            options["resume"] = {"checkpoint": last["payload"]["checkpoint"], "node_id": last["node_id"]}
        await blocking(cont.storage.runs.update, run_id, {"workflow_id": new_id, "options": options,
                                                          "app_version": runtime.APP_VERSION, "status": "running",
                                                          "pause": None}, f"upgrade:{new_id}")
        for w in await DBOS.list_workflows_async(workflow_id_prefix=p["workflow_id"],
                                                 status=["PENDING", "ENQUEUED"], load_input=False, load_output=False):
            await DBOS.cancel_workflow_async(w.workflow_id)
        with SetWorkflowID(new_id):
            await DBOS.fork_workflow_async(p["workflow_id"], 1, application_version=runtime.APP_VERSION)
        results.append({**item, "new_workflow_id": new_id})
    return results
