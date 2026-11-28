"""Issue intake (spec Section 13): queueing issues as runs."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from dbos import DBOS, SetWorkflowID

from factory.config import forge_sandbox_error
from factory.domain.issue import missing_spec_reason, parse_issue
from factory.domain.postmortem import overlay_snapshot
from factory.engine import runtime
from factory.engine.runtime import blocking, c

READY, APPROVE_PLAN, NEEDS_SPEC = "factory/ready", "factory/approve-plan", "needs-spec"
TERMINAL = ("succeeded", "failed", "stopped")


def parse_ref(ref: str) -> tuple[str, int]:
    m = re.fullmatch(r"\s*([\w.-]+/[\w.-]+)#(\d+)\s*", ref)
    if not m:
        from factory.engine.service import ServiceError

        raise ServiceError(f"expected OWNER/REPO#N, got {ref!r}")
    return m.group(1), int(m.group(2))


def run_id_for(repo: str, number: int, attempt: int) -> str:
    owner, name = repo.split("/", 1)
    return f"{owner}+{name}+{number}+{attempt}"


def slug(title: str) -> str:
    return (re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40].rstrip("-")) or "issue"


def active_run(repo: str, number: int) -> dict[str, Any] | None:
    storage = c().storage
    for fr in storage.forge_runs.for_issue(repo, number):
        run = storage.runs.get(fr["run_id"])
        if run and run["status"] not in TERMINAL and fr.get("state") == "active":
            return run
    return None


def prepare_forge_run(repo: str, number: int, source: str) -> dict[str, Any]:
    """Blocking and idempotent. Creates the run rows and consumes `factory/ready`; never starts the workflow."""
    cont = c()
    forge, storage = cont.forge, cont.storage
    assert forge is not None
    if (reason := forge_sandbox_error(cont.config)):
        from factory.engine.service import ServiceError

        raise ServiceError(reason)
    issue = forge.get_issue(repo, number)
    if issue.state != "open":
        return {"action": "skip", "reason": "issue is closed"}
    existing = active_run(repo, number)
    if existing:
        forge.set_labels(repo, number, [], [READY])
        return {"action": "skip", "reason": f"run {existing['id']} is already active", "run_id": existing["id"]}
    spec = parse_issue(issue.title, issue.body, issue.labels)
    if spec is None:
        forge.set_labels(repo, number, [NEEDS_SPEC], [READY])
        forge.upsert_comment(repo, number, f"issue-{number}:needs-spec",
                             "Factory did not start a run: " + missing_spec_reason(issue.body)
                             + "\n\nAdd a `## Acceptance criteria` section with criteria such as "
                               "`- [ ] AC1: <observable behavior>`, then add `factory/ready` again.")
        return {"action": "needs_spec"}
    attempt = storage.forge_runs.max_attempt(repo, number) + 1
    run_id = run_id_for(repo, number, attempt)
    base = spec.base or forge.default_branch(repo)
    branch = f"factory/{number}-{slug(issue.title)}"
    if attempt > 1:
        branch = f"{branch}-{attempt}"
    from factory.engine.service import round_cap_for

    criteria = [cr.model_dump() for cr in spec.criteria]
    options = {
        "issue": {"repo": repo, "number": number, "title": issue.title, "body": issue.body, "labels": issue.labels},
        "criteria": criteria, "acceptance_key": str(number), "scope": f"project:{repo}",
        "approve_plan": APPROVE_PLAN in issue.labels, "branch": branch, "base_branch": base,
        "sandbox": cont.config.sandbox.backend,
        "source": source, "incident": "incident" in issue.labels,
        "overlays": overlay_snapshot(storage.overlays.list("active")),
    }
    storage.runs.create({
        "id": run_id, "mode": "forge", "goal": issue.title, "graph_name": "issue", "status": "queued", "models": {},
        "repo_path": None, "round": 0, "round_cap": round_cap_for(issue.labels), "created_at": datetime.now(UTC),
        "workflow_id": run_id, "options": options, "tokens": {}, "app_version": runtime.APP_VERSION,
    }, f"run:{run_id}")
    storage.forge_runs.upsert(run_id, {"repo": repo, "issue_number": number, "attempt": attempt, "branch": branch,
                                       "base_branch": base, "state": "active"}, f"forge-run:{run_id}")
    forge.set_labels(repo, number, [], [READY, NEEDS_SPEC])
    return {"action": "start", "run_id": run_id}


async def start_run_workflow(run_id: str) -> None:
    from factory.engine.router import run_workflow

    with SetWorkflowID(run_id):
        await DBOS.start_workflow_async(run_workflow, run_id)


async def queue_issue(ref: str, source: str = "cli") -> dict[str, Any]:
    cont = c()
    if cont.forge is None:
        from factory.engine.service import ServiceError

        raise ServiceError("forge mode is not configured ([forge] backend)")
    repo, number = parse_ref(ref)
    res = await blocking(prepare_forge_run, repo, number, source)
    if res["action"] == "start":
        await start_run_workflow(res["run_id"])
        return {"run_id": res["run_id"], "created": True}
    if res.get("run_id"):
        return {"run_id": res["run_id"], "created": False, "notice": res.get("reason", "")}
    from factory.engine.service import ServiceError

    raise ServiceError({"needs_spec": "the issue has no parseable acceptance criteria; labelled needs-spec",
                        "skip": res.get("reason", "skipped")}[res["action"]], 409)


def queue_view() -> list[dict[str, Any]]:
    cont = c()
    out = []
    for repo in cont.config.forge.repos:
        seen: set[int] = set()
        for label in (READY, NEEDS_SPEC, "needs-human-review"):
            for i in cont.forge.list_issues(repo, [label]):
                if i.number in seen:
                    continue
                seen.add(i.number)
                run = active_run(repo, i.number)
                out.append({"repo": repo, "number": i.number, "title": i.title, "labels": i.labels,
                            "run_id": run["id"] if run else None,
                            "url": f"{cont.config.forge.url}/{repo}/issues/{i.number}"})
    return out
