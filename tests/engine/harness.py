"""In-process engine harness: one DBOS launch per test against a temp store."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dbos import DBOS

from factory.adapters.models import ScriptedModelFactory
from factory.adapters.notifiers import RecordingNotifier
from factory.adapters.sandbox_none import NoneSandbox
from factory.bootstrap import build_container
from factory.config import deep_merge, load_config
from factory.engine import runtime, service
from tests.conftest import default_storage_backend, storage_overrides


class Engine:
    def __init__(self, home: Path, script: Callable[..., Any], config: dict[str, Any] | None = None,
                 storage: str | None = None, **container_overrides: Any):
        base = {"sandbox": {"backend": "none"}, "judges": {"enabled": False}, "postmortem": {"enabled": False},
                "notify": {"backend": "recording", "desktop": False}}
        base = deep_merge(base, storage_overrides(storage or default_storage_backend()))
        self.cfg = load_config(home, deep_merge(base, config or {}))
        self.notifier = container_overrides.pop("notifier", None) or RecordingNotifier(home / "notifications.jsonl")
        self.script = script
        self.overrides = container_overrides

    async def __aenter__(self) -> Engine:
        notifier = self.notifier
        if self.cfg.forge_mode:
            from factory.adapters.notifiers import CompositeNotifier, GiteaNotifier
            from factory.engine.forge_projection import forge_escalation_handler

            notifier = CompositeNotifier([self.notifier, GiteaNotifier(forge_escalation_handler)])
        self.c = build_container(self.cfg, models=ScriptedModelFactory(self.script), notifier=notifier,
                                 sandboxes={"none": NoneSandbox()}, **self.overrides)
        self.lock = self.c.storage.acquire_singleton_lock()
        self.c.storage.migrate()
        self.c.storage.set_publisher(self.c.events.publish)
        await runtime.launch(self.c)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        runtime.shutdown()
        self.c.storage.close()
        self.lock.release()

    # ---- operations
    async def start(self, goal: str = "add two numbers", **req: Any) -> str:
        res = await service.start_run({"goal": goal, "sandbox": "none", **req})
        return res["run_id"]

    async def wait(self, run_id: str, timeout: float = 120) -> dict[str, Any]:
        from dbos._error import DBOSNonExistentWorkflowError

        run = await self.wait_for(lambda: self.run(run_id), timeout)
        for _ in range(100):
            try:
                handle = await DBOS.retrieve_workflow_async(run["workflow_id"])
                break
            except DBOSNonExistentWorkflowError:
                await asyncio.sleep(0.1)  # the rows exist; the workflow is about to start
        return await asyncio.wait_for(handle.get_result(), timeout)

    def run(self, run_id: str) -> dict[str, Any]:
        return self.c.storage.runs.get(run_id)

    async def wait_for(self, predicate: Callable[[], Any], timeout: float = 60) -> Any:
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            value = await asyncio.to_thread(predicate)
            if value:
                return value
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError("condition not met")
            await asyncio.sleep(0.1)

    async def confirm_failure(self, run_id: str) -> dict[str, Any]:
        """Answer the stage_fail pause with abort_run, which ends the run as failed."""
        from factory.engine import service

        pause = await self.wait_pause(run_id, "stage_fail")
        await service.resume(run_id, "abort_run", "", pause["pause_id"])
        return await self.wait(run_id)

    async def wait_pause(self, run_id: str, signal: str | None = None, timeout: float = 60,
                         not_id: str | None = None) -> dict[str, Any]:
        def check() -> dict[str, Any] | None:
            p = (self.run(run_id) or {}).get("pause") or {}
            if p.get("kind") == "human" and (signal is None or p.get("signal") == signal) and p.get("pause_id") != not_id:
                return p
            return None

        try:
            return await self.wait_for(check, timeout)
        except TimeoutError:
            raise TimeoutError(f"no pause {signal!r}; {self.describe(run_id)}") from None

    def describe(self, run_id: str) -> str:
        run = self.run(run_id) or {}
        lines = [f"status={run.get('status')} node={run.get('current_node')} error={run.get('error')}",
                 f"pause={run.get('pause')}", f"nodes={self.node_sequence(run_id)}"]
        for ev in self.events(run_id)[-25:]:
            lines.append(f"  {ev['kind']} {ev['node_id']} {str(ev['payload'])[:300]}")
        return "\n".join(lines)

    def events(self, run_id: str, *kinds: str) -> list[dict[str, Any]]:
        return self.c.storage.events.list(run_id, 0, 100000, list(kinds) or None)

    def outcomes(self, run_id: str, node: str | None = None) -> list[dict[str, Any]]:
        return [e["payload"]["outcome"] for e in self.events(run_id, "node_outcome") if node in (None, e["node_id"])]

    async def sweep(self, timeout: float = 60) -> list[int]:
        """A post-mortem sweep; waits for every post-mortem it enqueued."""
        import secrets

        from dbos import SetWorkflowID

        from factory.engine.postmortem import postmortem_sweep_now

        with SetWorkflowID(f"test-sweep-{secrets.token_hex(4)}"):
            handle = await DBOS.start_workflow_async(postmortem_sweep_now, "test")
        ids = await handle.get_result()
        for pid in ids:
            await self.wait_postmortem(pid, timeout)
        return ids

    async def wait_postmortem(self, postmortem_id: int, timeout: float = 60) -> dict[str, Any]:
        pm = self.c.storage.postmortems.get(postmortem_id)
        handle = await DBOS.retrieve_workflow_async(f"{pm['run_id']}/postmortem/{postmortem_id}")
        await asyncio.wait_for(handle.get_result(), timeout)
        return self.c.storage.postmortems.get(postmortem_id)

    def node_sequence(self, run_id: str) -> list[str]:
        return [e["node_id"] for e in self.events(run_id, "node_started")]

    async def steps(self, workflow_id: str) -> list[str]:
        return [s["function_name"] for s in await DBOS.list_workflow_steps_async(workflow_id)]
