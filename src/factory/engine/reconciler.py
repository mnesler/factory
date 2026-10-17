"""The forge reconciler (spec Section 13.4). Webhooks are hints; this is the truth.

Each pass is a set of idempotent steps; inbox messages are sent from workflow code with idempotency keys, so a
pass racing a webhook delivers each result once.
"""

from __future__ import annotations

import logging
import re
import shlex
from datetime import datetime
from typing import Any

from dbos import DBOS, SetWorkflowID

from factory.config import parse_duration
from factory.engine import inbox
from factory.engine.forge_service import READY, active_run, prepare_forge_run, start_run_workflow
from factory.engine.runtime import blocking, c

log = logging.getLogger("factory.reconciler")
COMMAND = re.compile(r"^\s*/factory\s+(steer|resume|stop)\b(.*)$", re.MULTILINE | re.DOTALL)
WRITERS = ("write", "admin", "owner")


def cron_for(interval: str) -> str:
    secs = int(parse_duration(interval))
    if secs < 60:
        return f"*/{max(1, secs)} * * * * *"
    return f"0 */{max(1, secs // 60)} * * * *"


# ---------------------------------------------------------------- pass 1: ready issues


@DBOS.step()
async def ready_issues(repo: str) -> list[dict[str, Any]]:
    def go() -> list[dict[str, Any]]:
        forge = c().forge
        out = []
        for issue in forge.list_issues(repo, [READY]):
            try:
                out.append({"number": issue.number, **prepare_forge_run(repo, issue.number, "label")})
            except Exception as exc:
                log.warning("could not queue %s#%s: %s", repo, issue.number, exc)
        return out

    return await blocking(go)


# ---------------------------------------------------------------- pass 2/3: CI results and PR state


def _runs_for(repo: str) -> list[dict[str, Any]]:
    storage = c().storage
    out = []
    for fr in storage.forge_runs.list():
        if fr["repo"] != repo or fr.get("state") != "active":
            continue
        run = storage.runs.get(fr["run_id"])
        if run and run["status"] not in ("succeeded", "failed", "stopped"):
            out.append({"run": run, "fr": fr})
    return out


@DBOS.step()
async def poll_ci(repo: str) -> list[dict[str, Any]]:
    from factory.engine.delivery import classify

    def go() -> list[dict[str, Any]]:
        cont = c()
        if cont.ci is None:
            return []
        msgs = []
        for item in _runs_for(repo):
            pause = item["run"].get("pause") or {}
            if pause.get("kind") != "ci":
                continue
            sha, build_no = pause["sha"], pause.get("build")
            build = cont.ci.get_build(repo, int(build_no)) if build_no else cont.ci.latest_build(repo, sha)
            if build is None or not (build.final or build.status == "blocked"):
                continue
            state = classify(build.status, build.errored_before_run)
            msgs.append({"workflow_id": pause["workflow_id"],
                         "msg": inbox.message("ci_result", state, sha=sha, build=str(build.number),
                                                        wait=pause.get("wait"))})
        return msgs

    return await blocking(go)


@DBOS.step()
async def poll_prs(repo: str) -> list[dict[str, Any]]:
    """PRs merged or closed outside Factory."""

    def go() -> list[dict[str, Any]]:
        cont = c()
        msgs = []
        for item in _runs_for(repo):
            fr, run = item["fr"], item["run"]
            if not fr.get("pr_number"):
                continue
            pr = cont.forge.get_pr(repo, fr["pr_number"])
            pause = run.get("pause") or {}
            if pr.merged and pause.get("kind") == "pr":
                msgs.append({"workflow_id": pause["workflow_id"],
                             "msg": inbox.message("pr_state", "merged", payload={"pr": pr.number})})
            elif pr.state == "closed" and not pr.merged:
                if pause.get("kind") == "pr":
                    msgs.append({"workflow_id": pause["workflow_id"],
                                 "msg": inbox.message("pr_state", "closed", payload={"pr": pr.number})})
                else:
                    msgs.append({"stop": run["id"], "reason": f"PR #{pr.number} was closed without merging",
                                 "request_id": f"pr-closed:{run['id']}:{pr.number}"})
        return msgs

    return await blocking(go)


# ---------------------------------------------------------------- pass 4: /factory comments


def parse_command(body: str) -> dict[str, Any] | None:
    m = COMMAND.search(body or "")
    if not m:
        return None
    verb, rest = m.group(1), m.group(2).strip()
    if verb == "steer":
        return {"verb": "steer", "message": rest} if rest else None
    if verb == "stop":
        return {"verb": "stop"}
    parts = rest.split(None, 1)
    if not parts or parts[0] not in ("continue", "approve", "steer", "restart_node", "abort_run"):
        return None
    return {"verb": "resume", "action": parts[0], "message": parts[1].strip() if len(parts) > 1 else ""}


@DBOS.step()
async def poll_comments(repo: str) -> list[dict[str, Any]]:
    def go() -> list[dict[str, Any]]:
        cont = c()
        forge, storage = cont.forge, cont.storage
        cursor = storage.cursors.get(repo)
        newest = cursor
        actions = []
        for item in _runs_for(repo):
            fr, run = item["fr"], item["run"]
            numbers = [fr["issue_number"]] + ([fr["pr_number"]] if fr.get("pr_number") else [])
            for number in numbers:
                for cm in forge.list_comments(repo, number, cursor):
                    newest = max(newest, cm.id)
                    cmd = parse_command(cm.body)
                    if cmd is None or cm.author == cont.config.forge.bot_user:
                        continue
                    if forge.user_permission(repo, cm.author) not in WRITERS:
                        continue  # only writers may drive a run; others are ignored
                    forge.react(repo, cm.id, "+1")
                    actions.append({**cmd, "run_id": run["id"], "comment_id": cm.id, "user": cm.author})
        if newest > cursor:
            storage.cursors.set(repo, newest)
        return actions

    return await blocking(go)


# ---------------------------------------------------------------- the pass


async def apply_actions(actions: list[dict[str, Any]]) -> None:
    from factory.engine import service

    for a in actions:
        try:
            if a.get("verb") == "steer":
                await service.steer(a["run_id"], a["message"], request_id=f"comment:{a['comment_id']}")
            elif a.get("verb") == "stop" or a.get("stop"):
                await service.stop(a.get("run_id") or a["stop"], a.get("reason", f"/factory stop by {a.get('user')}"),
                                   request_id=a.get("request_id") or f"comment:{a['comment_id']}")
            elif a.get("verb") == "resume":
                await service.resume(a["run_id"], a["action"], a.get("message", ""), user=a.get("user", ""),
                                     request_id=f"comment:{a['comment_id']}")
        except Exception as exc:
            log.info("comment action %s not applied: %s", a, exc)


@DBOS.step()
async def apply_comment_actions(actions: list[dict[str, Any]]) -> None:
    await apply_actions(actions)


@DBOS.workflow()
async def reconcile_repo(repo: str) -> dict[str, Any]:
    started = []
    for item in await ready_issues(repo):
        if item.get("action") == "start":
            await start_run_workflow(item["run_id"])
            started.append(item["run_id"])
    sends = await poll_ci(repo) + await poll_prs(repo)
    stops = [s for s in sends if s.get("stop")]
    for s in sends:
        if s.get("workflow_id"):
            await DBOS.send_async(s["workflow_id"], s["msg"], inbox.TOPIC,
                                  idempotency_key=inbox.idempotency_key(s["msg"]))
    actions = await poll_comments(repo)
    await apply_comment_actions(stops + actions)
    from factory.engine.incidents import resolve_incidents
    from factory.engine.release import poll_deployments

    await poll_deployments(repo)
    await resolve_incidents(repo)
    return {"started": started, "messages": len(sends), "actions": len(actions)}


@DBOS.workflow()
async def reconciler_scheduled(scheduled_at: datetime, context: Any) -> None:
    for repo in c().config.forge.repos:
        await reconcile_repo(repo)


async def trigger(repo: str, reason: str) -> str:
    """An immediate pass for one repo (webhooks, `factory forge sync`)."""
    wid = f"reconcile:{repo}:{reason}"
    with SetWorkflowID(wid):
        handle = await DBOS.start_workflow_async(reconcile_repo, repo)
    return handle.workflow_id


__all__ = ["active_run", "cron_for", "parse_command", "reconcile_repo", "reconciler_scheduled", "shlex", "trigger"]
