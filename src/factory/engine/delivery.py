"""Delivery nodes: PublishPR, AwaitCI, Merge (spec Section 9.11). They run in run_workflow, outside the code
queue, so waiting for CI or a human merge holds no code slot."""

from __future__ import annotations

import json
from typing import Any

from dbos import DBOS

from factory.config import parse_duration
from factory.domain.gate import VERIFY_TOML, acceptance_path
from factory.domain.globs import matches_any
from factory.domain.graph import Graph, Node
from factory.domain.normalize import normalize_error, short_hash
from factory.domain.outcome import Outcome, StageStatus
from factory.domain.truncation import truncate_output
from factory.domain.watchdog import detect_ci_repeat
from factory.engine.inbox import clock, wait_inbox
from factory.engine.runtime import blocking, c
from factory.engine.steps import PauseCounter, human_pause, jsonable, set_run, set_waiting, step_key


def _forge(run_id: str) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    cont = c()
    run = cont.storage.runs.get(run_id)
    fr = cont.storage.forge_runs.get(run_id)
    if cont.forge is None or fr is None:
        raise RuntimeError(f"run {run_id} is not a forge run")
    return cont.forge, run, fr


# ---------------------------------------------------------------- PublishPR


def pr_body(run_id: str, state: dict[str, Any]) -> str:
    cont = c()
    run = cont.storage.runs.get(run_id)
    fr = cont.storage.forge_runs.get(run_id)
    opts = run["options"]
    number = fr["issue_number"]
    link = f"Refs #{number}" if opts.get("incident") else f"Closes #{number}"
    lock = state.get("lock") or {}
    mapping = ""
    if lock:
        data = cont.workspace.read_at(run_id, lock["lock_sha"], acceptance_path(lock["key"]))
        mapping = data.decode(errors="replace") if data else ""
    ctx = state["ctx"]
    findings = ctx.get("review.findings") or []
    nits = "\n".join(f"- {f.get('path') or ''}{(':' + str(f['line'])) if f.get('line') else ''} {f['message']}"
                     for f in findings if f.get("severity") == "nit") or "none"
    tokens = state.get("tokens") or {}
    return (f"{link}\n\n### Acceptance mapping\n```toml\n{mapping}\n```\n\n"
            f"### Review\n**{ctx.get('review.decision', 'n/a')}** on `{str(ctx.get('review.sha', ''))[:12]}`\n\n"
            f"{ctx.get('agent.Review.rationale', '')}\n\nNits:\n{nits}\n\n"
            f"### Tokens\n{tokens.get('input', 0)} in / {tokens.get('output', 0)} out, "
            f"{tokens.get('requests', 0)} requests\n\n"
            f"Factory run: {cont.config.run_url(run_id)}\n\nFactory-Run: {run_id}")


@DBOS.step()
async def publish_pr(run_id: str, sha: str, body: str) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        cont = c()
        forge, run, fr = _forge(run_id)
        res = forge.push(fr["repo"], fr["branch"], sha, fr.get("last_pushed_sha"), cont.workspace.paths(run_id).snap)
        if res == "rejected":
            return {"result": "rejected", "remote_sha": forge.branch_sha(fr["repo"], fr["branch"])}
        cont.storage.forge_runs.upsert(run_id, {"last_pushed_sha": sha, "sealed_sha": sha}, f"pushed:{run_id}:{sha}")
        title = (run["options"].get("issue") or {}).get("title", run["goal"])
        pr = forge.ensure_pr(fr["repo"], fr["branch"], fr["base_branch"], title, body, draft=False)
        if pr.draft or pr.body != body:
            pr = forge.update_pr(fr["repo"], pr.number, title=title, body=body, draft=False)
        cont.storage.forge_runs.upsert(run_id, {"pr_number": pr.number}, f"pr:{run_id}:{pr.number}")
        return {"result": res, "pr": pr.number}

    return await blocking(go)


@DBOS.step()
async def overwrite_remote(run_id: str, sha: str, remote_sha: str) -> str:
    def go() -> str:
        cont = c()
        forge, _run, fr = _forge(run_id)
        cont.storage.forge_runs.upsert(run_id, {"last_pushed_sha": remote_sha}, f"overwrite:{run_id}:{remote_sha}")
        return forge.push(fr["repo"], fr["branch"], sha, remote_sha, cont.workspace.paths(run_id).snap)

    return await blocking(go)


@DBOS.step()
async def adopt_remote(run_id: str) -> str:
    def go() -> str:
        cont = c()
        forge, _run, fr = _forge(run_id)
        sha = cont.workspace.fetch_sha(run_id, forge.clone_url(fr["repo"]), fr["branch"])
        cont.storage.forge_runs.upsert(run_id, {"last_pushed_sha": sha}, f"adopt:{run_id}:{sha}")
        return sha

    return await blocking(go)


async def execute_publish(run_id: str, node: Node, state: dict[str, Any], counter: PauseCounter) -> Outcome:
    from factory.engine.router import Goto, Stop
    from factory.engine.tier0 import router_trip

    sha = state["ctx"].get("seal.sha") or state["sha"]
    body = await blocking(pr_body, run_id, state)
    res = await publish_pr(run_id, sha, body)
    if res["result"] == "rejected":
        detail = f"the run branch moved without Factory (remote at {str(res.get('remote_sha'))[:12]})"
        routed = await router_trip(run_id, node.id, "external_push", "external_push", 1, detail,
                                   {"remote_sha": res.get("remote_sha")}, state["scope"])
        answer = await human_pause(run_id, node.id, "external_push", counter, summary=detail,
                                   signature="external_push", watchdog_event_id=routed["watchdog_event_id"])
        if answer["action"] == "abort_run":
            raise Stop(answer.get("message") or "external push")
        if answer["action"] == "restart_node":
            await overwrite_remote(run_id, sha, res["remote_sha"])
            res = await publish_pr(run_id, sha, body)
        else:  # continue: adopt the pushed commits; they go back through Implement, Verify, Review and CI
            adopted = await adopt_remote(run_id)
            raise Goto("Implement", adopted)
    return Outcome.success(f"PR #{res.get('pr')} at {sha[:12]}")


# ---------------------------------------------------------------- AwaitCI


def classify(status: str, errored_before_run: bool) -> str:
    if status == "success":
        return "success"
    if status == "blocked":
        return "blocked"
    if status == "failure" and not errored_before_run:
        return "failure"
    return "error"


@DBOS.step()
async def fetch_ci_failures(run_id: str, repo: str, build: int) -> list[dict[str, Any]]:
    def go() -> list[dict[str, Any]]:
        cont = c()
        return [{"step": step, "log": truncate_output("ci_log", log)}
                for step, log in cont.ci.failed_step_logs(repo, build)] if cont.ci else []

    return await blocking(go)


@DBOS.step()
async def restart_ci(run_id: str, repo: str, build: int) -> int:
    def go() -> int:
        cont = c()
        prior = [r for r in cont.storage.ci_results.list(run_id=run_id) if r["pipeline"] == f"restart:{build}"]
        if prior:
            return int(prior[0]["failures"][0]["to"])  # a second restart of the same build is refused
        new = cont.ci.restart(repo, build)
        cont.storage.ci_results.insert({"run_id": run_id, "sha": "", "pipeline": f"restart:{build}",
                                        "result": "restarted", "failures": [{"to": new}]}, f"restart:{run_id}:{build}")
        return new

    return await blocking(go)


@DBOS.step()
async def record_ci(run_id: str, sha: str, build: Any, result: str, failures: list[dict[str, Any]]) -> None:
    await blocking(c().storage.ci_results.insert, {"run_id": run_id, "sha": sha, "pipeline": str(build),
                                                   "result": result, "failures": failures}, step_key())


@DBOS.step()
async def recorded_ci(run_id: str, sha: str) -> dict[str, Any] | None:
    """The finished build a previous AwaitCI visit already recorded for `sha`, if any."""

    def go() -> dict[str, Any] | None:
        done = [r for r in c().storage.ci_results.list(run_id=run_id, sha=sha)
                if r["result"] in ("success", "failure") and str(r["pipeline"]).isdigit()]
        return {"kind": "ci_result", "state": done[-1]["result"], "build": done[-1]["pipeline"]} if done else None

    return await blocking(go)


def ci_fingerprint(failures: list[dict[str, Any]]) -> str:
    parts = sorted(f"{f['step']}:{normalize_error(f.get('log', ''))}" for f in failures)
    return short_hash("\n".join(parts))


async def execute_await_ci(run_id: str, node: Node, state: dict[str, Any], counter: PauseCounter) -> Outcome:
    from factory.engine.router import Stop
    from factory.engine.tier0 import router_trip

    cont = c()
    sha = state["ctx"].get("seal.sha") or state["sha"]
    run = state.get("issue") or {}
    repo = run.get("repo")
    deadline = await clock() + parse_duration(cont.config.ci.timeout)
    build: int | None = None
    infra_failures = 0
    # A pushed SHA CI already finished (Implement changed nothing) gets no new build, and the reconciler's
    # repeat of its result is deduplicated: reuse the recorded result instead of waiting for one.
    prior = await recorded_ci(run_id, sha)
    while True:
        if prior:
            msg, prior = prior, None
        else:
            await set_waiting(run_id, {"kind": "ci", "workflow_id": DBOS.workflow_id, "sha": sha, "build": build,
                                       "repo": repo, "node_id": node.id})
            msg = await wait_inbox(run_id, "ci_result", deadline=deadline, sha=sha, build=build,
                                   states=["success", "failure", "error", "blocked"])
            await set_waiting(run_id, None)
        if msg.get("kind") == "control":
            raise Stop(msg.get("payload", {}).get("message", "stopped"))
        result = "error" if msg.get("kind") == "timeout" else msg["state"]
        build_no = msg.get("build") or build
        if result == "blocked":
            # A Protected repo holds a pipeline whose YAML differs from the signed config: never auto-approve.
            detail = (f"CI build {build_no} waits for approval: its pipeline definition differs from the signed "
                      "configuration")
            routed = await router_trip(run_id, node.id, "exit_check", "exit_check:pipeline_approval", 1, detail,
                                       {"build": build_no}, state["scope"])
            answer = await human_pause(run_id, node.id, "exit_check", counter, summary=detail,
                                       signature="exit_check:pipeline_approval",
                                       watchdog_event_id=routed["watchdog_event_id"])
            if answer["action"] == "abort_run":
                raise Stop(answer.get("message") or "pipeline approval")
            build = int(build_no) if build_no else None
            continue
        if result == "success":
            await record_ci(run_id, sha, build_no, "success", [])
            state["ci_sigs"] = []
            return Outcome.success("CI green", **{"ci.result": "success", "ci.sha": sha, "ci.failures": []})
        if result == "failure":
            failures = await fetch_ci_failures(run_id, repo, int(build_no))
            await record_ci(run_id, sha, build_no, "failure", failures)
            if await base_moved(run_id, state["base_sha"]):
                # CI tests the PR merged into its base. The base has moved since this branch took it, so the
                # failure may be a conflict with, or come from, the newer base, which Implement cannot see.
                # Merge brings the base in first (conflicts go to Implement, a clean merge back to Verify).
                return Outcome(status=StageStatus.SUCCESS, notes="CI failed and the base has moved: merging it",
                               context_updates={"ci.result": "stale_base", "ci.sha": sha, "ci.failures": failures})
            state["ci_sigs"].append(ci_fingerprint(failures))
            trip = detect_ci_repeat(state["ci_sigs"])
            state["_router_trips"] = [(trip, {"failures": failures})] if trip else []
            return Outcome(status=StageStatus.SUCCESS, notes=f"CI failed: {', '.join(f['step'] for f in failures)}",
                           context_updates={"ci.result": "failure", "ci.sha": sha, "ci.failures": failures})
        # error: infrastructure. Restart once, then escalate ci_infra. Not a round.
        await record_ci(run_id, sha, build_no, "error", [])
        infra_failures += 1
        if infra_failures >= 2 or build_no is None:
            detail = "CI timed out" if msg.get("kind") == "timeout" else f"CI infrastructure error on build {build_no}"
            routed = await router_trip(run_id, node.id, "ci_infra", "ci_infra", 1, detail, {"build": build_no},
                                       state["scope"])
            answer = await human_pause(run_id, node.id, "ci_infra", counter, summary=detail, signature="ci_infra",
                                       watchdog_event_id=routed["watchdog_event_id"])
            if answer["action"] == "abort_run":
                raise Stop(answer.get("message") or "ci_infra")
            infra_failures = 1
            deadline = await clock() + parse_duration(cont.config.ci.timeout)
        if build_no is not None:
            build = await restart_ci(run_id, repo, int(build_no))


@DBOS.step()
async def base_moved(run_id: str, base_sha: str) -> bool:
    def go() -> bool:
        cont = c()
        forge, _run, fr = _forge(run_id)
        return cont.workspace.fetch_base(run_id, forge.clone_url(fr["repo"]), fr["repo"], fr["base_branch"]) != base_sha

    return await blocking(go)


# ---------------------------------------------------------------- Merge


@DBOS.step()
async def pr_head(run_id: str) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        forge, _run, fr = _forge(run_id)
        if not fr.get("pr_number"):
            return {"head_sha": None}
        pr = forge.get_pr(fr["repo"], fr["pr_number"])
        return {"head_sha": pr.head_sha, "merged": pr.merged, "state": pr.state, "mergeable": pr.mergeable,
                "pr": pr.number}

    return await blocking(go)


async def refresh_pr_head(run_id: str, state: dict[str, Any]) -> None:
    if state.get("mode") != "forge":
        return
    info = await pr_head(run_id)
    state["ctx"]["merge.pr_head_sha"] = info.get("head_sha")


@DBOS.step()
async def merge_pr_step(run_id: str, sha: str) -> dict[str, Any]:
    def go() -> dict[str, Any]:
        cont = c()
        forge, _run, fr = _forge(run_id)
        res = forge.merge_pr(fr["repo"], fr["pr_number"], sha, cont.config.delivery.merge_style,
                             f"Factory-Run: {run_id}")
        merged = res.sha or forge.get_pr(fr["repo"], fr["pr_number"]).merge_sha
        if merged:
            cont.storage.forge_runs.upsert(run_id, {"merged_sha": merged}, f"merged:{run_id}:{merged}")
        return {"result": res.result}

    return await blocking(go)


@DBOS.step()
async def update_branch(run_id: str, sha: str, lock: dict[str, Any] | None, base_sha: str) -> dict[str, Any]:
    """Merge the moved base into the run branch and rebase the lock (Section 9.11)."""

    def go() -> dict[str, Any]:
        cont = c()
        ws = cont.workspace
        forge, _run, fr = _forge(run_id)
        new_base = ws.fetch_base(run_id, forge.clone_url(fr["repo"]), fr["repo"], fr["base_branch"])
        if new_base == base_sha:
            return {"result": "unchanged"}
        if lock:
            base_changed = set(ws.changed_paths(run_id, base_sha, new_base))
            lock_changed = set(ws.changed_paths(run_id, base_sha, lock["lock_sha"]))
            both = sorted(p for p in lock["paths"] if p in base_changed and p in lock_changed)
            if both:
                return {"result": "lock_conflict", "paths": both}
        merged = ws.merge(run_id, sha, new_base, f"Merge {fr['base_branch']} into {fr['branch']}")
        result = "updated"
        if merged.sha is None:
            # Implement resolves the conflict markers in place, starting from the conflicted merge commit.
            result, merged.sha = "conflict", merged.conflicted_sha
        new_lock = None
        if lock:
            new_lock = dict(lock)
            added = [p for p in ws.files_at(run_id, new_base) if p not in ws.files_at(run_id, base_sha)
                     and matches_any(p, lock.get("tests", []) + lock.get("test_config", []))]
            new_lock["regression"] = sorted(set(lock["regression"]) | set(added))
            new_lock["paths"] = sorted(set(new_lock["acceptance"]) | set(new_lock["regression"]))
            new_lock["lock_sha"] = merged.sha  # carries the base's versions of locked paths it alone changed
            new_lock["base_sha"] = new_base
        ws.restore(run_id, merged.sha, cont.config.sandbox.clean_exclude)
        return {"result": result, "sha": merged.sha, "base_sha": new_base, "lock": new_lock,
                "conflicts": merged.conflicts}

    return await blocking(go)


async def execute_merge(run_id: str, graph: Graph, node: Node, state: dict[str, Any], counter: PauseCounter) -> Outcome:
    from factory.engine import gate as gate_steps
    from factory.engine.router import Stop, check_exit_checks
    from factory.engine.tier0 import router_trip

    cont = c()
    await refresh_pr_head(run_id, state)
    await check_exit_checks(run_id, graph, node, state, counter)
    sha = state["ctx"].get("seal.sha") or state["sha"]
    info = await pr_head(run_id)
    if info.get("merged"):
        return Outcome.success("already merged", **{"merge.result": "merged"})
    # Arriving with stale_base, CI was red: bring the base in instead of merging.
    if info.get("mergeable") and state["ctx"].get("ci.result") == "success":
        if cont.config.delivery.merge == "auto":
            res = await merge_pr_step(run_id, sha)
            if res["result"] in ("merged", "already_merged"):
                return Outcome.success("merged", **{"merge.result": "merged"})
        else:
            await set_run(run_id, {"status": "awaiting_merge"})
            await set_waiting(run_id, {"kind": "pr", "workflow_id": DBOS.workflow_id, "pr": info.get("pr"),
                                       "node_id": node.id}, "awaiting_merge")
            msg = await wait_inbox(run_id, "pr_state", states=["merged", "closed"])
            await set_waiting(run_id, None, "running")
            if msg.get("kind") == "control" or msg.get("state") == "closed":
                raise Stop("the PR was closed without merging")
            return Outcome.success("merged by a human", **{"merge.result": "merged"})
    while True:
        res = await update_branch(run_id, sha, state.get("lock"), state["base_sha"])
        if res["result"] == "lock_conflict":
            detail = "the base branch and AuthorAcceptance both changed locked paths: " + ", ".join(res["paths"])
            routed = await router_trip(run_id, node.id, "lock_conflict", "lock_conflict", 1, detail, res,
                                       state["scope"])
            answer = await human_pause(run_id, node.id, "lock_conflict", counter, summary=detail,
                                       signature="lock_conflict", watchdog_event_id=routed["watchdog_event_id"])
            if answer["action"] == "abort_run":
                raise Stop(answer.get("message") or "lock conflict")
            continue
        break
    if res["result"] == "unchanged":
        # Not mergeable without a base change: let a human look at it.
        detail = "the PR is not mergeable and the base did not move"
        routed = await router_trip(run_id, node.id, "exit_check", "exit_check:mergeable", 1, detail, info,
                                   state["scope"])
        answer = await human_pause(run_id, node.id, "exit_check", counter, summary=detail,
                                   signature="exit_check:mergeable", watchdog_event_id=routed["watchdog_event_id"])
        if answer["action"] == "abort_run":
            raise Stop(answer.get("message") or "not mergeable")
        return Outcome.success("retry merge", **{"merge.result": "updated"})
    state["sha"] = res["sha"]
    state["base_sha"] = res["base_sha"]
    if res.get("lock"):
        state["lock"] = res["lock"]
        state["baseline"] = await gate_steps.rebaseline(run_id, res["base_sha"], res["lock"])
        await set_run(run_id, {"lock_sha": res["lock"]["lock_sha"], "base_sha": res["base_sha"]})
    if res["result"] == "conflict":
        state["steering"].append("Merging the base branch conflicted in: " + ", ".join(res["conflicts"])
                                 + ". The files contain conflict markers; resolve them, keeping both intents.")
        return Outcome.success("base conflicts", **{"merge.result": "conflict", "merge.conflicts": res["conflicts"]})
    return Outcome.success("merged the base into the branch", **{"merge.result": "updated", "merge.conflicts": []})


async def execute_delivery(run_id: str, graph: Graph, node: Node, state: dict[str, Any],
                           counter: PauseCounter) -> Outcome:
    if node.type == "publish_pr":
        return await execute_publish(run_id, node, state, counter)
    if node.type == "await_ci":
        return await execute_await_ci(run_id, node, state, counter)
    if node.type == "merge":
        return await execute_merge(run_id, graph, node, state, counter)
    raise RuntimeError(f"unknown delivery node {node.type}")


__all__ = ["VERIFY_TOML", "execute_delivery", "json", "jsonable", "refresh_pr_head"]
