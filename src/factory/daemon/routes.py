"""REST and SSE routes. Every action goes through `factory.engine.service`, the same path the CLI uses."""

from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from factory.container import Container
from factory.daemon.app import (
    ApplyRequest,
    RepoCreate,
    ResumeRequest,
    RunRequest,
    SteerRequest,
    StopRequest,
    get_container,
)
from factory.daemon.sse import stream
from factory.engine import service

router = APIRouter(prefix="/api")

_SHA = re.compile(r"[0-9a-f]{4,64}")
FILE_VIEW_LIMIT = 512 * 1024


def _sha(value: str) -> str:
    """Revisions from the client reach git as arguments, so only bare hex object names are accepted."""
    if not _SHA.fullmatch(value):
        raise HTTPException(400, f"not a commit SHA: {value!r}")
    return value


def _last_event_id(request: Request, after: int | None) -> int:
    header = request.headers.get("last-event-id")
    if header and header.isdigit():
        return int(header)
    return after if after is not None else 0


# ---------------------------------------------------------------- runs


@router.get("/runs")
async def runs(limit: int = 200) -> list[dict[str, Any]]:
    return await service.list_runs(limit)


@router.post("/runs")
async def create_run(req: RunRequest) -> dict[str, Any]:
    return await service.start_run(req.model_dump())


@router.get("/runs/{run_id}")
async def run(run_id: str) -> dict[str, Any]:
    return await service.get_run(run_id)


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, request: Request, after: int | None = None,
                     c: Container = Depends(get_container)) -> EventSourceResponse:
    return EventSourceResponse(stream(c, run_id, _last_event_id(request, after)), ping=None)


@router.get("/runs/{run_id}/events.json")
async def run_events_json(run_id: str, after: int = 0, limit: int = 1000, kinds: str | None = None,
                          c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    return await asyncio.to_thread(c.storage.events.list, run_id, after, limit,
                                   kinds.split(",") if kinds else None)


@router.get("/events")
async def all_events(request: Request, after: int | None = None,
                     c: Container = Depends(get_container)) -> EventSourceResponse:
    return EventSourceResponse(stream(c, None, _last_event_id(request, after)), ping=None)


@router.post("/runs/{run_id}/steer")
async def steer(run_id: str, req: SteerRequest) -> dict[str, Any]:
    return await service.steer(run_id, req.message, req.node, req.request_id)


@router.post("/runs/{run_id}/resume")
async def resume(run_id: str, req: ResumeRequest) -> dict[str, Any]:
    return await service.resume(run_id, req.action, req.message, req.pause_id, request_id=req.request_id)


@router.post("/runs/{run_id}/stop")
async def stop(run_id: str, req: StopRequest | None = None) -> dict[str, Any]:
    req = req or StopRequest()
    return await service.stop(run_id, req.reason, req.request_id)


@router.post("/runs/{run_id}/apply")
async def apply(run_id: str, req: ApplyRequest) -> dict[str, Any]:
    return await service.apply(run_id, req.merge, req.patch, req.new_repo)


@router.get("/runs/{run_id}/diff")
async def diff(run_id: str, a: str, b: str, c: Container = Depends(get_container)) -> dict[str, Any]:
    if not c.workspace.exists(run_id):
        raise HTTPException(404, "no workspace for this run")
    text = await asyncio.to_thread(c.workspace.diff, run_id, _sha(a), _sha(b))
    return {"diff": text}


@router.get("/runs/{run_id}/git")
async def git_view(run_id: str, limit: int = 200) -> dict[str, Any]:
    return await service.git_view(run_id, max(1, min(limit, 1000)))


@router.get("/runs/{run_id}/file")
async def file_at(run_id: str, sha: str, path: str, c: Container = Depends(get_container)) -> dict[str, Any]:
    if not c.workspace.exists(run_id):
        raise HTTPException(404, "no workspace for this run")
    data = await asyncio.to_thread(c.workspace.read_at, run_id, _sha(sha), path)
    if data is None:
        raise HTTPException(404, f"{path} does not exist at {sha[:10]}")
    binary = b"\0" in data[:8000]
    text = None if binary else data[:FILE_VIEW_LIMIT].decode(errors="replace")
    return {"path": path, "sha": sha, "size": len(data), "binary": binary, "text": text,
            "truncated": not binary and len(data) > FILE_VIEW_LIMIT}


@router.get("/runs/{run_id}/patch")
async def patch(run_id: str, c: Container = Depends(get_container)) -> Response:
    run = await service.get_run(run_id)
    base, head = run["run"].get("base_sha"), run["run"].get("head_sha")
    if not base or not head or not c.workspace.exists(run_id):
        raise HTTPException(404, "the run has no changes yet")
    text = await asyncio.to_thread(c.workspace.export_patch, run_id, base, head)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", run_id)
    return Response(text, media_type="text/x-diff; charset=utf-8",
                    headers={"content-disposition": f'attachment; filename="{name}.patch"'})


@router.get("/runs/{run_id}/details")
async def details(run_id: str, c: Container = Depends(get_container)) -> dict[str, Any]:
    s = c.storage
    return {
        "handoffs": await asyncio.to_thread(s.handoffs.list, run_id),
        "watchdog": await asyncio.to_thread(s.watchdog.list, run_id),
        "verdicts": await asyncio.to_thread(s.verdicts.list, run_id),
        "reviews": await asyncio.to_thread(s.reviews.list, run_id=run_id),
        "ci": await asyncio.to_thread(s.ci_results.list, run_id=run_id),
        "postmortems": await asyncio.to_thread(s.postmortems.list, run_id),
    }


@router.get("/blobs/{digest}")
async def blob(digest: str, c: Container = Depends(get_container)) -> Response:
    data = await asyncio.to_thread(c.storage.blobs.get, digest)
    if data is None:
        raise HTTPException(404)
    return Response(data, media_type="text/plain; charset=utf-8")


@router.get("/models")
async def models() -> list[dict[str, Any]]:
    return service.model_stages()


@router.get("/graphs/{name}")
async def graph(name: str, approve_plan: bool = False) -> dict[str, Any]:
    from factory.domain import graphs  # noqa: F401
    from factory.domain.graph import get_graph

    return get_graph(name, approve_plan=approve_plan).to_dict()


# ---------------------------------------------------------------- repos, upgrades


@router.get("/repos")
async def repos() -> list[dict[str, Any]]:
    return await asyncio.to_thread(service.list_repos)


@router.post("/repos")
async def create_repo(req: RepoCreate) -> dict[str, Any]:
    path = await asyncio.to_thread(service.create_repo, req.name)
    return {"path": str(path)}


@router.get("/upgrade-runs")
async def pending_upgrades() -> list[dict[str, Any]]:
    return await service.upgrade_runs(dry_run=True)


@router.post("/upgrade-runs")
async def upgrade_runs() -> list[dict[str, Any]]:
    return await service.upgrade_runs()


# ---------------------------------------------------------------- memory and calibration


@router.get("/memory")
async def memory(status: str | None = None, c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    return await asyncio.to_thread(c.storage.memory.list, status)


@router.get("/memory/{memory_id}")
async def memory_item(memory_id: int, c: Container = Depends(get_container)) -> dict[str, Any]:
    row = await asyncio.to_thread(c.storage.memory.get, memory_id)
    if row is None:
        raise HTTPException(404)
    return row


@router.post("/memory/{memory_id}/{action}")
async def memory_action(memory_id: int, action: str, c: Container = Depends(get_container)) -> dict[str, Any]:
    from factory.engine.memory import set_status

    if action not in ("retire", "confirm"):
        raise HTTPException(400, "action must be retire or confirm")
    if await asyncio.to_thread(c.storage.memory.get, memory_id) is None:
        raise HTTPException(404)
    await asyncio.to_thread(set_status, memory_id, "retired" if action == "retire" else "confirmed")
    return await asyncio.to_thread(c.storage.memory.get, memory_id)


# ---------------------------------------------------------------- post-mortems, lessons, overlays (Section 12.3-12.5)


class LessonEdit(BaseModel):
    text: str


class LessonAccept(BaseModel):
    merge: bool = False
    user: str = ""


class OverlayCreate(BaseModel):
    target: str
    text: str


@router.get("/postmortems")
async def postmortems(status: str | None = None, c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    return await asyncio.to_thread(c.storage.postmortems.list, None, status)


@router.get("/postmortems/{postmortem_id}")
async def postmortem_item(postmortem_id: int, c: Container = Depends(get_container)) -> dict[str, Any]:
    row = await asyncio.to_thread(c.storage.postmortems.get, postmortem_id)
    if row is None:
        raise HTTPException(404)
    return row


@router.post("/postmortems/sweep")
async def postmortem_sweep() -> dict[str, Any]:
    import secrets

    from dbos import DBOS, SetWorkflowID

    from factory.engine.postmortem import postmortem_sweep_now

    with SetWorkflowID(f"postmortem-sweep:{secrets.token_hex(4)}"):
        handle = await DBOS.start_workflow_async(postmortem_sweep_now, "api")
    return {"pending": await handle.get_result()}


@router.post("/runs/{run_id}/postmortem")
async def run_postmortem(run_id: str, wait: bool = False, c: Container = Depends(get_container)) -> dict[str, Any]:
    from dbos import DBOS

    from factory.engine.postmortem import request_postmortem

    res = await request_postmortem(run_id)
    if wait:
        handle = await DBOS.retrieve_workflow_async(f"{run_id}/postmortem/{res['postmortem_id']}")
        await handle.get_result()
        return await asyncio.to_thread(c.storage.postmortems.get, res["postmortem_id"]) or res
    return res


@router.get("/lessons")
async def lessons(status: str | None = None, kind: str | None = None,
                  c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    return await asyncio.to_thread(c.storage.lessons.list, status, None, kind)


@router.get("/lessons/{lesson_id}")
async def lesson_item(lesson_id: int, c: Container = Depends(get_container)) -> dict[str, Any]:
    row = await asyncio.to_thread(c.storage.lessons.get, lesson_id)
    if row is None:
        raise HTTPException(404)
    return row


@router.post("/lessons/{lesson_id}/accept")
async def lesson_accept(lesson_id: int, req: LessonAccept | None = None) -> dict[str, Any]:
    from factory.engine.postmortem import accept_lesson

    req = req or LessonAccept()
    return await asyncio.to_thread(accept_lesson, lesson_id, req.user, req.merge)


@router.post("/lessons/{lesson_id}/reject")
async def lesson_reject(lesson_id: int) -> dict[str, Any]:
    from factory.engine.postmortem import reject_lesson

    return await asyncio.to_thread(reject_lesson, lesson_id)


@router.post("/lessons/{lesson_id}/edit")
async def lesson_edit(lesson_id: int, req: LessonEdit) -> dict[str, Any]:
    from factory.engine.postmortem import edit_lesson

    return await asyncio.to_thread(edit_lesson, lesson_id, req.text)


@router.get("/overlays")
async def overlays(c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    return await asyncio.to_thread(c.storage.overlays.list)


@router.post("/overlays")
async def overlay_create(req: OverlayCreate) -> dict[str, Any]:
    from factory.engine.postmortem import add_overlay

    return await asyncio.to_thread(add_overlay, req.target, req.text)


@router.post("/overlays/{overlay_id}/{action}")
async def overlay_action(overlay_id: int, action: str) -> dict[str, Any]:
    from factory.engine.postmortem import set_overlay_status

    if action not in ("disable", "enable"):
        raise HTTPException(400, "action must be disable or enable")
    return await asyncio.to_thread(set_overlay_status, overlay_id, "disabled" if action == "disable" else "active")


@router.get("/calibration")
async def calibration() -> list[dict[str, Any]]:
    from dataclasses import asdict

    from factory.domain.calibration import report
    from factory.engine.judges import calibration_settings, labelled_history

    rows = await asyncio.to_thread(lambda: report(labelled_history(), calibration_settings()))
    return [asdict(r) for r in rows]


# ---------------------------------------------------------------- credentials (write-only, stored in Drone)


class CredentialRef(BaseModel):
    app: str
    name: str
    env: str | None = None  # a declared app credential for this environment
    repo: str | None = None  # or a pipeline secret of the "app" or "deploy" repo
    user: str = ""


class CredentialSet(CredentialRef):
    value: str


class _AppBody(BaseModel):
    app: str


def _credentials_call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    from factory.engine.credentials import CredentialError

    async def run() -> Any:
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except CredentialError as e:
            raise HTTPException(400, str(e)) from e
    return run()


@router.get("/credentials")
async def credential_apps() -> dict[str, Any]:
    from factory.engine import credentials

    return {"apps": credentials.apps()}


@router.get("/credentials/status")
async def credential_status(app: str) -> dict[str, Any]:
    from factory.engine import credentials

    return await _credentials_call(credentials.status, app)


@router.post("/credentials")
async def credential_set(req: CredentialSet) -> dict[str, Any]:
    from factory.engine import credentials

    return await _credentials_call(credentials.set_value, req.app, req.name, req.value, req.env, req.repo,
                                   req.user)


@router.post("/credentials/delete")
async def credential_delete(req: CredentialRef) -> dict[str, Any]:
    from factory.engine import credentials

    return await _credentials_call(credentials.delete_value, req.app, req.name, req.env, req.repo, req.user)


@router.post("/credentials/sync")
async def credential_sync(body: _AppBody) -> dict[str, Any]:
    from factory.engine import credentials

    return await _credentials_call(credentials.sync_pipeline, body.app)


# ---------------------------------------------------------------- forge, releases, incidents


class _RepoBody(BaseModel):
    repo: str | None = None


@router.post("/forge/gitea/webhook")
async def gitea_webhook(request: Request, c: Container = Depends(get_container)) -> dict[str, Any]:
    import logging

    from factory.engine import reconciler
    from factory.ports.forge import Rejected

    if c.forge is None:
        raise HTTPException(404, "forge mode is not configured")
    body = await request.body()
    event = c.forge.verify_webhook(dict(request.headers), body)
    if isinstance(event, Rejected):
        logging.getLogger("factory.webhook").warning("rejected webhook: %s", event.reason)
        raise HTTPException(401, event.reason)
    fresh = await asyncio.to_thread(c.storage.deliveries.record, event.delivery_id or "none", event.repo, event.kind)
    if fresh and event.repo in c.config.forge.repos:
        await reconciler.trigger(event.repo, f"delivery:{event.delivery_id}")
        await asyncio.to_thread(c.storage.deliveries.mark_processed, event.delivery_id)
    return {"accepted": True, "duplicate": not fresh}


@router.post("/forge/sync")
async def forge_sync(body: _RepoBody, c: Container = Depends(get_container)) -> dict[str, Any]:
    import secrets

    from factory.engine import reconciler

    if c.forge is None:
        raise HTTPException(404, "forge mode is not configured")
    repos = [body.repo] if body.repo else c.config.forge.repos
    ids = [await reconciler.trigger(r, f"sync:{secrets.token_hex(4)}") for r in repos]
    return {"passes": ids}


@router.get("/forge/queue")
async def forge_queue(c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    from factory.engine.forge_service import queue_view

    if c.forge is None:
        raise HTTPException(404, "forge mode is not configured")
    return await asyncio.to_thread(queue_view)


@router.post("/forge/onboard")
async def forge_onboard(body: _RepoBody, c: Container = Depends(get_container)) -> dict[str, Any]:
    from factory.engine.forge_projection import onboard

    if c.forge is None or not body.repo:
        raise HTTPException(400, "forge mode is not configured, or no repo given")
    return await asyncio.to_thread(onboard, body.repo)


@router.get("/forge/link")
async def forge_link(repo: str, issue: int | None = None, pr: int | None = None, branch: str | None = None,
                     path: str = "", c: Container = Depends(get_container)) -> Response:
    from urllib.parse import quote

    from fastapi.responses import RedirectResponse

    if branch:
        return RedirectResponse(f"{c.config.forge.url}/{repo}/src/branch/{quote(branch)}/{quote(path)}")
    kind = "pulls" if pr else "issues"
    return RedirectResponse(f"{c.config.forge.url}/{repo}/{kind}/{pr or issue}")


@router.get("/releases")
async def releases(app: str | None = None, c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    rows = await asyncio.to_thread(c.storage.deployments.list, **({"app": app} if app else {}))
    return rows


@router.get("/incidents")
async def incidents(c: Container = Depends(get_container)) -> list[dict[str, Any]]:
    return await asyncio.to_thread(c.storage.incidents.list)


@router.post("/incidents/poll")
async def incidents_poll(c: Container = Depends(get_container)) -> dict[str, Any]:
    import secrets

    from dbos import DBOS, SetWorkflowID

    from factory.engine.incidents import incident_poll_now

    if c.observability is None:
        raise HTTPException(404, "observability is not configured")
    with SetWorkflowID(f"incident-poll:{secrets.token_hex(4)}"):
        handle = await DBOS.start_workflow_async(incident_poll_now, "api")
    return {"started": await handle.get_result()}


@router.get("/incidents/{incident_id}")
async def incident(incident_id: int, c: Container = Depends(get_container)) -> dict[str, Any]:
    row = await asyncio.to_thread(c.storage.incidents.get, incident_id)
    if row is None:
        raise HTTPException(404)
    return row
