"""Release records (spec Section 16.5). Factory never deploys; it records what the deploy repos report."""

from __future__ import annotations

from typing import Any

from dbos import DBOS

from factory.engine.runtime import blocking, c


def deploy_repo_for(app_repo: str) -> str:
    rel = c().config.release.apps
    return rel.get(app_repo) or f"{app_repo}-deploy"


ENV_BRANCHES = {"main": "dev", "staging": "staging", "prod": "prod"}


def sha_from_image(image: str) -> str:
    """`registry/app:<git sha>@sha256:<digest>` -> the Git SHA."""
    import re

    m = re.search(r":([0-9a-f]{7,40})@sha256:", image)
    return m.group(1) if m else ""


def record_deployments(app_repo: str) -> int:
    cont = c()
    forge, storage = cont.forge, cont.storage
    deploy = deploy_repo_for(app_repo)
    recorded = 0
    for branch, env in ENV_BRANCHES.items():
        try:
            head = forge.branch_sha(deploy, branch)
        except Exception:
            return recorded
        if not head:
            continue
        digest = (forge.get_file(deploy, "image.digest", branch) or "").strip()
        git_sha = sha_from_image(digest)
        statuses = forge.get_statuses(deploy, head)
        if not statuses:
            continue
        state = "healthy" if all(s.state == "success" for s in statuses) else (
            "failed" if any(s.state in ("failure", "error") for s in statuses) else "deploying")
        if state == "deploying":
            continue
        pr_number, run_id, issue = _trace(app_repo, git_sha)
        res = storage.deployments.insert({
            "app": app_repo, "environment": env, "git_sha": git_sha or head, "digest": digest,
            "revision": head, "status": state, "pr_number": pr_number, "run_id": run_id, "issue_number": issue,
        }, f"deploy:{deploy}:{branch}:{head}:{state}")
        recorded += int(res.inserted)
    return recorded


def _trace(app_repo: str, git_sha: str) -> tuple[int | None, str | None, int | None]:
    """Map a deployed Git SHA to its PR, run and issue."""
    if not git_sha:
        return None, None, None
    for fr in c().storage.forge_runs.list():
        if fr["repo"] == app_repo and git_sha in (fr.get("merged_sha"), fr.get("sealed_sha")):
            return fr.get("pr_number"), fr["run_id"], fr["issue_number"]
    return None, None, None


def trace_sha(app_repo: str, git_sha: str) -> dict[str, Any]:
    pr, run_id, issue = _trace(app_repo, git_sha)
    return {"pr": pr, "run_id": run_id, "issue": issue}


@DBOS.step()
async def poll_deployments(repo: str) -> int:
    if c().forge is None:
        return 0
    return await blocking(record_deployments, repo)
