"""Gitea as a projection of run state (spec Section 14)."""

from __future__ import annotations

import json
import logging
from typing import Any

from dbos import DBOS

from factory.engine.runtime import blocking, c
from factory.ports.notifier import Notification

log = logging.getLogger("factory.forge")

STATE_PREFIX = "factory-state/"
STAGE_FOR_NODE = {
    "Plan": "planning", "AuthorAcceptance": "authoring", "ApprovePlan": "authoring", "CheckRed": "authoring",
    "Implement": "implementing", "Verify": "verifying", "Review": "reviewing", "Seal": "ci", "PublishPR": "ci",
    "AwaitCI": "ci", "Merge": "merging",
}
TERMINAL_LABEL = {"succeeded": "merged", "failed": "failed", "stopped": "stopped", "needs_migration": "failed"}
ALL_STATE_LABELS = [STATE_PREFIX + s for s in
                    ("planning", "authoring", "implementing", "verifying", "reviewing", "ci", "merging",
                     "merged", "failed", "stopped")]
LABELS = (
    [{"name": "factory/ready", "color": "#0e8a16", "description": "Queue this issue for Factory"},
     {"name": "factory/approve-plan", "color": "#5319e7", "description": "Pause for plan approval"},
     {"name": "needs-human-review", "color": "#d93f0b", "description": "Factory is waiting on a human"},
     {"name": "needs-spec", "color": "#fbca04", "description": "The issue lacks acceptance criteria"},
     {"name": "complexity:simple", "color": "#c2e0c6"}, {"name": "complexity:complex", "color": "#f9d0c4"},
     {"name": "incident", "color": "#b60205"}, {"name": "needs-spec-review", "color": "#fbca04"}]
    + [{"name": f"severity:{s}", "color": "#e99695"} for s in ("critical", "high", "medium", "low")]
    + [{"name": lab, "color": "#1d76db", "exclusive": True} for lab in ALL_STATE_LABELS]
)


def _forge_ctx(run_id: str) -> tuple[Any, dict[str, Any], dict[str, Any]] | None:
    cont = c()
    run = cont.storage.runs.get(run_id)
    fr = cont.storage.forge_runs.get(run_id)
    if not run or run["mode"] != "forge" or not fr or cont.forge is None:
        return None
    return cont.forge, run, fr


def init_forge_workspace(run_id: str) -> str:
    cont = c()
    got = _forge_ctx(run_id)
    if got is None:
        raise RuntimeError(f"run {run_id} has no forge context")
    forge, _run, fr = got
    return cont.workspace.init_forge(run_id, forge.clone_url(fr["repo"]), fr["repo"], fr["base_branch"], fr["branch"])


def project_labels(run_id: str, node_id: str | None, status: str) -> None:
    got = _forge_ctx(run_id)
    if got is None:
        return
    forge, _run, fr = got
    if status in TERMINAL_LABEL:
        desired = STATE_PREFIX + TERMINAL_LABEL[status]
        c().storage.forge_runs.upsert(run_id, {"state": "done"}, f"forge-run-done:{run_id}")
        remove = [lab for lab in ALL_STATE_LABELS if lab != desired] + ["needs-human-review"]
    else:
        stage = STAGE_FOR_NODE.get(node_id or "")
        if stage is None:
            return
        desired = STATE_PREFIX + stage
        remove = [lab for lab in ALL_STATE_LABELS if lab != desired]
    forge.set_labels(fr["repo"], fr["issue_number"], [desired], remove)


@DBOS.step()
async def project_state(run_id: str, node_id: str | None, status: str) -> None:
    """Recomputes the state labels on every transition, overwriting manual edits (Section 14.1)."""
    try:
        await blocking(project_labels, run_id, node_id, status)
    except Exception as exc:
        log.warning("label projection for %s failed: %s", run_id, exc)


def plan_markdown(plan: dict[str, Any]) -> str:
    tasks = "\n".join(f"{i}. {t}" for i, t in enumerate(plan.get("tasks", []), 1))
    crit = "\n".join(f"- **{cr['id']}** ({cr.get('source', 'human')}): {cr['text']}" for cr in plan.get("criteria", []))
    return f"### Factory plan\n\n{tasks}\n\n#### Acceptance criteria\n{crit}\n\n#### Build\n{plan.get('build', '')}"


@DBOS.step()
async def post_plan_comment(run_id: str, plan: dict[str, Any]) -> None:
    def post() -> None:
        got = _forge_ctx(run_id)
        if got:
            forge, _run, fr = got
            forge.upsert_comment(fr["repo"], fr["issue_number"], f"{run_id}:plan", plan_markdown(plan))

    await blocking(post)


async def post_lock_amended_comment(run_id: str, body: str, diff: str) -> None:
    def post() -> None:
        got = _forge_ctx(run_id)
        if got:
            forge, _run, fr = got
            text = f"**Locked tests were repaired.** {body}\n\n```diff\n{diff[:6000]}\n```"
            forge.upsert_comment(fr["repo"], fr["issue_number"], f"{run_id}:lock_amended", text)

    await blocking(post)


def on_resume(run_id: str) -> None:
    got = _forge_ctx(run_id)
    if got:
        forge, _run, fr = got
        forge.set_labels(fr["repo"], fr["issue_number"], [], ["needs-human-review"])


# ---------------------------------------------------------------- escalation through Gitea (Section 14.5)


def transcript(run_id: str) -> str:
    storage = c().storage
    events = storage.events.list(run_id, 0, 100000)
    rounds: dict[int, list[str]] = {}
    rnd = 0
    for e in events:
        p = e["payload"]
        if e["kind"] == "node_started":
            rnd = p.get("round", rnd)
            rounds.setdefault(rnd, []).append(f"- ▶ {e['node_id']}")
        elif e["kind"] == "node_outcome":
            o = p["outcome"]
            note = (o.get("notes") or o.get("failure_reason") or "")[:200]
            rounds.setdefault(rnd, []).append(f"  - {o['status']}: {note}")
        elif e["kind"] == "verify" and not p.get("ok"):
            rounds.setdefault(rnd, []).append(f"  - failing tests: {', '.join(p.get('failing_ids', [])[:20])}")
        elif e["kind"] == "review_verdicts":
            for f in p.get("findings", []):
                rounds.setdefault(rnd, []).append(f"  - review [{f.get('severity')}]: {f.get('message', '')[:200]}")
        elif e["kind"] == "ci_results" and p.get("result") != "success":
            rounds.setdefault(rnd, []).append(f"  - CI {p.get('result')}: {json.dumps(p.get('failures'))[:300]}")
        elif e["kind"] == "watchdog_events" and not p.get("suppressed"):
            rounds.setdefault(rnd, []).append(f"  - watchdog: {p.get('signal')} ({p.get('signature')})")
        elif e["kind"] == "judge_verdicts":
            rounds.setdefault(rnd, []).append(
                f"  - tier {p.get('tier')} verdict: {p.get('action')} (confidence {p.get('confidence')})")
        elif e["kind"] == "handoffs" and (p.get("payload") or {}).get("message"):
            rounds.setdefault(rnd, []).append(f"  - steering: {p['payload']['message'][:200]}")
    parts = ["### Factory transcript"]
    for r in sorted(rounds):
        body = "\n".join(rounds[r])
        parts.append(f"<details><summary>Round {r}</summary>\n\n{body}\n\n</details>")
    parts.append(f"\nFull record: {c().config.run_url(run_id)}")
    return "\n\n".join(parts)


def escalation_comment(run_id: str, n: Notification) -> str:
    actions = n.actions or ["continue", "abort_run"]
    cmds = "\n".join(f"- `/factory resume {a}{' <message>' if a == 'steer' else ''}`" for a in actions)
    verdicts = n.extra.get("verdicts") or []
    suggested = next((v for v in reversed(verdicts) if v.get("tier") == 2), None)
    lines = [f"### Factory needs a human: `{n.signal}`", "", n.body, ""]
    if suggested:
        lines += [f"The judges suggest **{suggested.get('action')}** (confidence {suggested.get('confidence')}): "
                  f"{suggested.get('steering_message', '')}", ""]
    lines += ["Answer with one of:", cmds, "", f"Run: {n.url}"]
    return "\n".join(lines)


def forge_escalation_handler(n: Notification) -> None:
    """Draft PR at the current SHA, transcript and escalation comments, `needs-human-review` (14.5)."""
    cont = c()
    got = _forge_ctx(n.run_id)
    if got is None:
        return
    forge, run, fr = got
    repo, branch = fr["repo"], fr["branch"]
    head = run.get("head_sha") or run.get("base_sha")
    pr_number = fr.get("pr_number")
    if head and head != run.get("base_sha"):
        res = forge.push(repo, branch, head, fr.get("last_pushed_sha"), cont.workspace.paths(n.run_id).snap)
        if res in ("pushed", "noop"):
            cont.storage.forge_runs.upsert(n.run_id, {"last_pushed_sha": head}, f"esc-push:{n.run_id}:{head}")
            title = (run["options"].get("issue") or {}).get("title", run["goal"])
            pr = forge.ensure_pr(repo, branch, fr["base_branch"], title,
                                 f"Draft: Factory escalated (`{n.signal}`).\n\nRefs #{fr['issue_number']}", draft=True)
            pr_number = pr.number
            cont.storage.forge_runs.upsert(n.run_id, {"pr_number": pr.number}, f"esc-pr:{n.run_id}:{pr.number}")
    if pr_number:
        forge.upsert_comment(repo, pr_number, f"{n.run_id}:transcript", transcript(n.run_id))
    forge.upsert_comment(repo, fr["issue_number"], f"{n.run_id}:escalation", escalation_comment(n.run_id, n))
    forge.set_labels(repo, fr["issue_number"], ["needs-human-review"], [])


def onboard(repo: str) -> dict[str, Any]:
    """Labels, webhook, branch protection, onboarding PR; refuses repos whose Drone setup leaks secrets."""
    from factory.engine.templates import onboarding_files, signed_pipeline

    cont = c()
    forge, cfg = cont.forge, cont.config
    if forge is None:
        raise RuntimeError("forge mode is not configured")
    problems = []
    if cont.ci is not None:
        settings = cont.ci.repo_settings(repo)
        if not settings.protected:
            problems.append("the repo is not marked Protected in Drone")
        leaked = [s for s in settings.pull_request_secrets if s not in ("sonar_token",)]
        if leaked:
            problems.append(f"secrets available to pull_request events: {', '.join(leaked)}")
    if problems:
        return {"onboarded": False, "problems": problems}
    import os

    forge.ensure_labels(repo, LABELS)
    hook = cfg.forge.webhook_url or f"{cfg.public_url}/api/forge/gitea/webhook"
    forge.ensure_webhook(repo, hook, os.environ.get("FACTORY_GITEA_WEBHOOK_SECRET", ""))
    base = forge.default_branch(repo)
    approvals = 1 if cfg.delivery.merge == "human" else 0
    forge.protect_branch(repo, base, [cfg.ci.required_context], approvals)
    files = onboarding_files(repo, forge.get_file(repo, ".factory/verify.toml") is not None,
                             forge.get_file(repo, "pyproject.toml") is not None,
                             forge.get_file(repo, "go.mod") is not None,
                             forge.get_file(repo, "package.json") is not None,
                             forge.get_file(repo, ".gitignore"))
    if cont.ci is not None and (hmac := cont.ci.sign(repo, files[".drone.yml"])):
        # Protected repos only run signed pipelines without approval; a later edit invalidates the signature.
        files[".drone.yml"] = signed_pipeline(files[".drone.yml"], hmac)
    pr = forge.open_files_pr(repo, "factory/onboarding", "Onboard Factory",
                             "Adds the Factory issue template, CI pipeline and gate configuration. "
                             "Review `.factory/verify.toml` and the pipeline before merging.", files)
    return {"onboarded": True, "pr": pr.number, "files": sorted(files)}
