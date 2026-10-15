"""REST and SSE routes. Every action goes through `factory.engine.service`, the same path the CLI uses."""

from __future__ import annotations

import asyncio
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
    text = await asyncio.to_thread(c.workspace.diff, run_id, a, b)
    return {"diff": text}


@router.get("/runs/{run_id}/details")
async def details(run_id: str, c: Container = Depends(get_container)) -> dict[str, Any]:
    s = c.storage
    return {
        "handoffs": await asyncio.to_thread(s.handoffs.list, run_id),
        "watchdog": await asyncio.to_thread(s.watchdog.list, run_id),
        "verdicts": await asyncio.to_thread(s.verdicts.list, run_id),
        "reviews": await asyncio.to_thread(s.reviews.list, run_id=run_id),
        "ci": await asyncio.to_thread(s.ci_results.list, run_id=run_id),
    }


@router.get("/blobs/{digest}")
async def blob(digest: str, c: Container = Depends(get_container)) -> Response:
    data = await asyncio.to_thread(c.storage.blobs.get, digest)
    if data is None:
        raise HTTPException(404)
    return Response(data, media_type="text/plain; charset=utf-8")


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


@router.get("/calibration")
async def calibration() -> list[dict[str, Any]]:
    from dataclasses import asdict

    from factory.domain.calibration import report
    from factory.engine.judges import calibration_settings, labelled_history

    rows = await asyncio.to_thread(lambda: report(labelled_history(), calibration_settings()))
    return [asdict(r) for r in rows]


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
async def forge_link(repo: str, issue: int | None = None, pr: int | None = None,
                     c: Container = Depends(get_container)) -> Response:
    from fastapi.responses import RedirectResponse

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
