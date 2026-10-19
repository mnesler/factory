"""DBOS runtime: pinned workflow version, queues, launch (spec Sections 4, 5.4, 5.6)."""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from dbos import DBOS, DBOSConfig, Queue

from factory.container import Container, container, install

log = logging.getLogger("factory.runtime")

# Bump N only for a change that alters the step sequence of an existing workflow (Section 5.6).
WORKFLOW_COMPAT_N = 2
APP_VERSION = f"factory-wf-{WORKFLOW_COMPAT_N}"

T = TypeVar("T")


def app_version() -> str:
    return APP_VERSION

_queues: dict[str, Queue] = {}
_queues_ready: asyncio.Event | None = None
_launched = False


async def blocking[T](fn: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run blocking I/O (database, git, files) off the event loop."""
    return await asyncio.to_thread(functools.partial(fn, *args, **kwargs))


def c() -> Container:
    return container()


async def queue(name: str) -> Queue:
    """The registered queue. Recovered workflows can run before queues are registered, so wait for them."""
    for _ in range(600):
        q = _queues.get(name)
        if q is not None:
            return q
        await asyncio.sleep(0.05)
    raise RuntimeError(f"queue {name!r} was never registered")


def dbos_config(cont: Container) -> DBOSConfig:
    cfg: DBOSConfig = {
        "name": "factory",
        "system_database_url": cont.storage.dbos_system_database_url(),
        "application_version": app_version(),
        "run_admin_server": False,
        "log_level": "WARNING",
        "otel_attribute_format": "semconv",
        # Spans only: the providers and exporters are installed by factory.telemetry before launch.
        "enable_otlp": cont.config.telemetry.enabled and cont.config.telemetry.traces,
    }
    return cfg


async def launch(cont: Container) -> None:
    """Install the container, register workflows and agents, launch DBOS, then register queues."""
    global _launched
    install(cont)
    from factory.engine import registry

    registry.register_agents(cont)
    DBOS(config=dbos_config(cont))
    DBOS.launch()
    # `daemon.concurrency` bounds the model sessions that write code (codergen workflows), not whole code phases: a
    # phase paused for a human used to hold its slot, so two unanswered pauses stopped every other run.
    _queues["code"] = await DBOS.register_queue_async("code", polling_interval_sec=0.2)
    _queues["work"] = await DBOS.register_queue_async(
        "work", worker_concurrency=cont.config.daemon.concurrency, polling_interval_sec=0.2)
    _queues["aux"] = await DBOS.register_queue_async("aux", polling_interval_sec=0.1)
    await registry.register_schedules(cont)
    _launched = True


def shutdown() -> None:
    global _launched
    if _launched:
        try:
            DBOS.destroy(destroy_registry=False)
        except Exception as exc:
            log.warning("DBOS shutdown: %s", exc)
    _queues.clear()
    _launched = False
    install(None)


def is_launched() -> bool:
    return _launched


def run_async[T](coro: Awaitable[T]) -> T:
    return asyncio.run(coro)  # type: ignore[arg-type]
