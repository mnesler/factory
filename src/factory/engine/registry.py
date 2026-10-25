"""Registers every workflow, agent and schedule before DBOS.launch() (spec Section 5.2 rule 4)."""

from __future__ import annotations

import logging

from dbos import DBOS

from factory.container import Container
from factory.engine import (  # noqa: F401 - importing registers the workflows and steps
    coder,
    codergen,
    delivery,
    forge_projection,
    gate,
    inbox,
    incidents,
    judges,
    maintenance,
    nodes,
    postmortem,
    reconciler,
    release,
    router,
    tier0,
    tools,
)

log = logging.getLogger("factory.registry")


def register_agents(cont: Container) -> None:
    """Agents are module-level with stable names; their models resolve through the container at request time."""
    _ = (codergen.CODERGEN_AGENT, codergen.PLAN_AGENT, judges.TIER1_AGENT, judges.TIER2_AGENT,
         judges.REVIEW_AGENT, judges.JUDGE_NODE_AGENT, postmortem.POSTMORTEM_AGENT)


async def register_schedules(cont: Container) -> None:
    schedules = [("factory-blob-sweep", maintenance.blob_sweep_scheduled, "0 17 3 * * *")]
    if cont.config.postmortem.enabled:
        schedules.append(("factory-postmortem-sweep", postmortem.postmortem_sweep_scheduled,
                          reconciler.cron_for(cont.config.postmortem.sweep_interval)))
    if cont.config.forge_mode and cont.forge is not None:
        schedules.append(("factory-reconciler", reconciler.reconciler_scheduled,
                          reconciler.cron_for(cont.config.forge.reconcile_interval)))
    if cont.observability is not None:
        schedules.append(("factory-incident-poller", incidents.incident_poller_scheduled,
                          reconciler.cron_for(cont.config.observability.poll_interval)))
    existing = {s["schedule_name"]: s for s in await _list_schedules()}
    for name, fn, cron in schedules:
        current = existing.get(name)
        if current and current.get("schedule") == cron:
            continue
        if current:
            try:
                await DBOS.delete_schedule_async(name)
            except Exception as exc:
                log.warning("could not replace schedule %s: %s", name, exc)
        try:
            await DBOS.create_schedule_async(schedule_name=name, workflow_fn=fn, schedule=cron)
        except Exception as exc:
            log.warning("could not create schedule %s: %s", name, exc)


async def _list_schedules() -> list[dict]:
    try:
        return [dict(s) if isinstance(s, dict) else s.__dict__ for s in await DBOS.list_schedules_async()]
    except Exception:
        return []
