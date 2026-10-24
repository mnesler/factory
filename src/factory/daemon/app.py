"""The daemon: FastAPI hosting the DBOS runtime (spec Section 4)."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from factory import __version__
from factory.config import Config
from factory.container import Container, container

log = logging.getLogger("factory.daemon")
STATIC = Path(__file__).resolve().parent.parent / "static"


def get_container() -> Container:
    return container()


class RunRequest(BaseModel):
    goal: str | None = None
    repo: str | None = None
    new_repo: str | None = None
    greenfield: bool = False
    graph: str | None = None
    approve_plan: bool = False
    models: dict[str, str] = {}
    suite: str | None = None
    sandbox: str | None = None
    coder: str | None = None
    run_id: str | None = None
    issue: str | None = None


class SuiteRequest(BaseModel):
    suite: str = ""  # empty clears the default


class ProviderBlockRequest(BaseModel):
    provider: str
    model: str = ""  # empty blocks the host for every model
    blocked: bool = True


class ProviderPinRequest(BaseModel):
    provider: str
    model: str
    pinned: bool = True


class SteerRequest(BaseModel):
    message: str
    node: str | None = None
    request_id: str | None = None


class ResumeRequest(BaseModel):
    action: str
    message: str = ""
    pause_id: str | None = None
    request_id: str | None = None


class StopRequest(BaseModel):
    reason: str = "stopped by user"
    request_id: str | None = None


class ApplyRequest(BaseModel):
    merge: bool = False
    patch: str | None = None
    new_repo: str | None = None


class RepoCreate(BaseModel):
    name: str


def prepare(cfg: Config, container_overrides: dict[str, Any] | None = None) -> tuple[Container, Any]:
    """Build the container and take the singleton lock, before anything can recover a workflow."""
    from factory.bootstrap import build_container

    cont = build_container(cfg, **(container_overrides or {}))
    lock = cont.storage.acquire_singleton_lock()  # raises LockHeld
    return cont, lock


def create_app(cfg: Config, container_overrides: dict[str, Any] | None = None,
               prepared: tuple[Container, Any] | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")
        from factory import telemetry
        from factory.engine import runtime

        cont, lock = prepared or prepare(cfg, container_overrides)
        telemetry.setup(cfg.telemetry)
        try:
            cont.storage.migrate()
            cont.storage.set_publisher(cont.events.publish)
            await runtime.launch(cont)
            from factory.engine.service import pending_upgrades

            stale = await pending_upgrades()
            if stale:
                log.warning("%d run(s) are pending under an older workflow version; run `factory upgrade-runs`: %s",
                            len(stale), ", ".join(s["run_id"] for s in stale))
            if cfg.incidents.auto_queue:
                log.warning("[incidents] auto_queue is enabled for %s: untrusted alert and log text reaches an agent "
                            "without a human reading it first", cfg.incidents.auto_queue)
            yield
        finally:
            runtime.shutdown()
            telemetry.flush()
            cont.storage.close()
            lock.release()

    # Section 4.1: trace commands, not the UI's polling, live feed and static files.
    app = FastAPI(title="Factory", version=__version__, lifespan=lifespan,
                  telemetry={"operation_spans": False, "exclude": lambda scope: scope.get("method") in ("GET", "HEAD")})

    from factory.engine.service import ServiceError

    @app.exception_handler(ServiceError)
    async def _service_error(request: Request, exc: ServiceError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    from factory.daemon import routes

    app.include_router(routes.router)

    @app.get("/api/health")
    async def health(c: Container = Depends(get_container)) -> dict[str, Any]:
        return {"ok": True, "pid": os.getpid(), "version": __version__, "home": str(c.config.home),
                "storage": c.config.storage.backend, "forge": c.config.forge.backend or None}

    if STATIC.is_dir() and (STATIC / "index.html").exists():
        if (STATIC / "_next").is_dir():
            app.mount("/_next", StaticFiles(directory=STATIC / "_next"), name="next")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> Response:
            if path.startswith("api/"):
                raise HTTPException(404)
            for candidate in (STATIC / path, STATIC / path / "index.html", STATIC / f"{path}.html"):
                if candidate.is_file() and STATIC in candidate.resolve().parents:
                    return FileResponse(candidate)
            return FileResponse(STATIC / "index.html")
    else:
        @app.get("/", include_in_schema=False)
        async def index() -> HTMLResponse:
            return HTMLResponse("<!doctype html><title>Factory</title><h1>Factory daemon</h1>"
                                "<p>The web UI is not built. Run <code>make web</code>.</p>")

    return app


def verify_gitea_signature(secret: str, body: bytes, signature: str) -> bool:
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature or "")


def serve(cfg: Config) -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("alembic").setLevel(logging.WARNING)
    app = create_app(cfg, prepared=prepare(cfg))
    uvicorn.run(app, host=cfg.daemon.host, port=cfg.daemon.port, log_level="warning", timeout_graceful_shutdown=3)


__all__ = ["asyncio", "create_app", "serve"]
