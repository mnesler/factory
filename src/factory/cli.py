"""The `factory` CLI (spec Section 20.1): a thin client of the daemon's HTTP API."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import typer

from factory.config import Config, load_config

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Factory: a durable software factory.")
memory_app = typer.Typer(help="Inspect and curate memory.", invoke_without_command=True)
forge_app = typer.Typer(help="Forge (Gitea) operations.")
stack_app = typer.Typer(help="Manage the local delivery stack (stack/compose.yaml).")
incidents_app = typer.Typer(help="Incidents with linked issues and runs.", invoke_without_command=True)
lessons_app = typer.Typer(help="Review lessons from post-mortems.", invoke_without_command=True)
overlays_app = typer.Typer(help="Manage prompt overlays.", invoke_without_command=True)
app.add_typer(memory_app, name="memory")
app.add_typer(lessons_app, name="lessons")
app.add_typer(overlays_app, name="overlays")
app.add_typer(forge_app, name="forge")
app.add_typer(stack_app, name="stack")
app.add_typer(incidents_app, name="incidents")

TERMINAL = ("succeeded", "failed", "stopped", "needs_migration")


def cfg() -> Config:
    return load_config()


def base_url(c: Config | None = None) -> str:
    c = c or cfg()
    return f"http://127.0.0.1:{c.daemon.port}"


def _client():
    import httpx

    return httpx.Client(base_url=base_url(), timeout=httpx.Timeout(60, connect=5))


def daemon_alive() -> bool:
    import httpx

    try:
        return httpx.get(base_url() + "/api/health", timeout=2).status_code == 200
    except httpx.HTTPError:
        return False


def ensure_daemon() -> None:
    if daemon_alive():
        return
    c = cfg()
    c.home.mkdir(parents=True, exist_ok=True)
    log = open(c.home / "daemon.log", "ab")  # noqa: SIM115 - handed to the detached daemon
    detach: dict[str, Any] = (
        {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
        if sys.platform == "win32" else {"start_new_session": True})
    subprocess.Popen([sys.executable, "-m", "factory.cli", "serve"], **detach, stdout=log,
                     stderr=log, stdin=subprocess.DEVNULL, env={**os.environ, "PYDANTIC_AI_NO_BANNER": "1"})
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if daemon_alive():
            return
        time.sleep(0.25)
    typer.echo(f"The daemon did not start; see {c.home / 'daemon.log'}", err=True)
    raise typer.Exit(1)


def api(method: str, path: str, **kw: Any) -> Any:
    ensure_daemon()
    with _client() as cl:
        r = cl.request(method, path, **kw)
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail")
        except ValueError:
            detail = r.text
        typer.echo(f"error: {detail}", err=True)
        raise typer.Exit(1)
    return r.json()


def rid(run_id: str) -> str:
    return quote(run_id, safe="")


# ---------------------------------------------------------------- event formatting


def fmt_event(e: dict[str, Any]) -> str | None:
    k, p, node = e["kind"], e.get("payload") or {}, e.get("node_id") or ""
    if k == "node_started":
        return f"▶ {node}" + (f" (visit {p.get('visit')})" if p.get("visit", 1) > 1 else "")
    if k == "node_outcome":
        o = p["outcome"]
        mark = "✓" if o["status"] in ("SUCCESS", "PARTIAL_SUCCESS") else ("·" if o["status"] == "SKIPPED" else "✗")
        note = o.get("notes") or o.get("failure_reason") or ""
        return f"{mark} {node}: {o['status']}" + (f" — {note[:160]}" if note else "")
    if k == "tool_call":
        args = p.get("args") or {}
        what = args.get("path") or args.get("command") or args.get("pattern") or ""
        return f"    {p['tool']} {str(what)[:100]}" + (" (error)" if p.get("error") else "")
    if k == "runs":
        if p.get("pause") and (p["pause"] or {}).get("kind") == "human":
            pz = p["pause"]
            acts = " | ".join(pz.get("actions", []))
            return (f"⏸ paused: {pz.get('signal')} at {pz.get('node_id')}: {pz.get('summary', '')[:200]}\n"
                    f"  answer with: factory resume {e['run_id']} --action <{acts}> [-m MSG]")
        if p.get("status") in TERMINAL:
            return f"■ run {p['status']}" + (f": {p.get('error')}" if p.get("error") else "")
        return None
    if k == "watchdog_events":
        return f"⚠ {p.get('signal')} ({p.get('signature')})" + (" [suppressed]" if p.get("suppressed") else "")
    if k == "judge_verdicts":
        return f"⚖ tier {p.get('tier')}: {p.get('action')} ({p.get('confidence')})"
    if k == "handoffs":
        return f"✉ {p.get('kind')} → {p.get('to_node')}: {(p.get('payload') or {}).get('message', '')[:120]}"
    if k in ("verify", "check_red"):
        if k == "verify":
            return f"    verify: {'ok' if p.get('ok') else 'failing ' + ', '.join(p.get('failing_ids', [])[:5])}" + \
                (f" tamper={p['tamper']}" if p.get("tamper") else "")
        return f"    checkred: {p.get('result')}"
    if k == "review_verdicts":
        return f"    review: {p.get('decision')} ({len(p.get('findings') or [])} findings)"
    if k == "ci_results":
        return f"    ci: {p.get('result')}"
    return None


def follow(path: str, after: int = 0, until_run: str | None = None) -> None:
    import httpx

    ensure_daemon()
    last = after
    while True:
        try:
            headers = {"Last-Event-ID": str(last)} if last else {}
            with httpx.stream("GET", base_url() + path, headers=headers, timeout=httpx.Timeout(None, connect=5)) as r:
                for ev in _parse_sse(r.iter_lines()):
                    if ev.get("id"):
                        last = int(ev["id"])
                    if not ev.get("data"):
                        continue
                    e = json.loads(ev["data"])
                    line = fmt_event(e)
                    if line:
                        typer.echo(line)
                    p = e.get("payload") or {}
                    if until_run and e["kind"] == "runs" and p.get("status") in TERMINAL and p.get("finished_at"):
                        return
        except (httpx.HTTPError, KeyboardInterrupt) as exc:
            if isinstance(exc, KeyboardInterrupt):
                return
            time.sleep(2)
            ensure_daemon()


def _parse_sse(lines: Iterator[str]) -> Iterator[dict[str, str]]:
    ev: dict[str, str] = {}
    for line in lines:
        if line == "":
            if ev:
                yield ev
            ev = {}
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        ev[field] = ev.get(field, "") + ("\n" if field == "data" and field in ev else "") + value


# ---------------------------------------------------------------- commands


@app.command()
def serve() -> None:
    """Run the daemon in the foreground."""
    from factory.daemon.app import serve as _serve
    from factory.ports.storage import LockHeld

    try:
        _serve(cfg())
    except LockHeld as exc:
        typer.echo(f"factory serve: {exc}", err=True)
        raise typer.Exit(1) from None


@app.command()
def run(
    goal: str | None = typer.Argument(None, help="The goal, in one line."),
    repo: Path | None = typer.Option(None, help="Local repository (default: the current directory)."),
    new_repo: str | None = typer.Option(None, "--new-repo", help="Create a new repository for the run."),
    greenfield: bool = typer.Option(False, help="Start from an empty repository."),
    graph: str | None = typer.Option(None, help="Graph name."),
    approve_plan: bool = typer.Option(False, "--approve-plan", help="Pause for plan approval before Implement."),
    model: list[str] = typer.Option([], "--model", help="ROLE=SLUG model override (repeatable)."),
    suite: str | None = typer.Option(None, "--suite", help="Model suite, e.g. claude or open-weight; --model wins."),
    sandbox: str | None = typer.Option(None, help="Sandbox backend; `none` runs tools on this machine."),
    coder: str | None = typer.Option(None, help="Inner-loop engine for this run: factory or opencode."),
    run_id: str | None = typer.Option(None, "--run-id"),
    issue: str | None = typer.Option(None, "--issue", help="Queue a forge issue OWNER/REPO#N."),
    follow_: bool = typer.Option(False, "--follow", help="Stream the run's events."),
) -> None:
    """Start a standalone run, or queue a forge issue."""
    if issue:
        res = api("POST", "/api/runs", json={"issue": issue})
    else:
        if not goal:
            typer.echo("error: a goal is required (or --issue)", err=True)
            raise typer.Exit(2)
        models = {}
        for m in model:
            role, _, slug = m.partition("=")
            if not slug:
                typer.echo(f"error: --model expects ROLE=SLUG, got {m!r}", err=True)
                raise typer.Exit(2)
            models[role] = slug
        if sandbox == "none":
            typer.echo("warning: --sandbox=none runs agent tools directly on this machine, without isolation.",
                       err=True)
        body = {"goal": goal, "repo": str((repo or Path.cwd()).resolve()) if not (greenfield or new_repo) else None,
                "new_repo": new_repo, "greenfield": greenfield, "graph": graph, "approve_plan": approve_plan,
                "models": models, "suite": suite, "sandbox": sandbox, "coder": coder, "run_id": run_id}
        res = api("POST", "/api/runs", json=body)
    if res.get("notice"):
        typer.echo(f"note: {res['notice']}", err=True)
    typer.echo(res["run_id"])
    if follow_:
        follow(f"/api/runs/{rid(res['run_id'])}/events", until_run=res["run_id"])


@app.command()
def repos(create: str | None = typer.Option(None, "--create", help="Create a new repository.")) -> None:
    """List local repos under [repos] roots, or create one."""
    if create:
        typer.echo(api("POST", "/api/repos", json={"name": create})["path"])
        return
    for r in api("GET", "/api/repos"):
        typer.echo(r["path"])


@app.command()
def status(run_id: str | None = typer.Argument(None)) -> None:
    """The run list, or one run's node states, round and token usage."""
    if not run_id:
        rows = api("GET", "/api/runs")
        for r in rows:
            tokens = r.get("tokens") or {}
            typer.echo(f"{r['id']:<44} {r['status']:<16} {r.get('current_node') or '':<18} "
                       f"round {r.get('round', 0)}/{r.get('round_cap', 0)}  "
                       f"tok {tokens.get('input', 0)}/{tokens.get('output', 0)}  ${r.get('cost', 0):.2f}  "
                       f"{r['goal'][:50]}")
        pending = api("GET", "/api/upgrade-runs")
        if pending:
            typer.echo(f"\n{len(pending)} run(s) pending under an older workflow version: factory upgrade-runs")
        return
    d = api("GET", f"/api/runs/{rid(run_id)}")
    r = d["run"]
    tokens = r.get("tokens") or {}
    typer.echo(f"{r['id']}  {r['status']}  graph={r['graph_name']}  round {r.get('round')}/{r.get('round_cap')}")
    typer.echo(f"goal: {r['goal']}")
    typer.echo(f"tokens: in {tokens.get('input', 0)}  out {tokens.get('output', 0)}  "
               f"requests {tokens.get('requests', 0)}")
    story = f"  (all attempts at the issue: ${r['story_cost']:.2f})" if "story_cost" in r else ""
    typer.echo(f"cost: ${r.get('cost', 0):.2f}{story}")
    if r.get("error"):
        typer.echo(f"error: {r['error']}")
    for n in d["nodes"]:
        typer.echo(f"  {n['id']:<20} {n['status']:<16} visits {n['visits']}")
    pause = r.get("pause") or {}
    if pause.get("kind") == "human":
        typer.echo(f"\npaused: {pause.get('signal')} at {pause.get('node_id')}: {pause.get('summary', '')}")
        for v in pause.get("verdicts", []):
            typer.echo(f"  tier {v.get('tier')}: {v.get('action')} ({v.get('confidence')}) "
                       f"{v.get('steering_message', '')}")
        typer.echo(f"actions: {', '.join(pause.get('actions', []))}")
    elif pause.get("kind"):
        typer.echo(f"\nwaiting: {pause.get('kind')}")


@app.command()
def logs(run_id: str, follow_: bool = typer.Option(False, "--follow", "-f")) -> None:
    """The run's event stream."""
    if follow_:
        follow(f"/api/runs/{rid(run_id)}/events", until_run=run_id)
        return
    for e in api("GET", f"/api/runs/{rid(run_id)}/events.json", params={"limit": 100000}):
        line = fmt_event(e)
        if line:
            typer.echo(line)


@app.command()
def steer(run_id: str, message: str, node: str | None = typer.Option(None, "--node")) -> None:
    """Write a steer handoff (default: the current node)."""
    api("POST", f"/api/runs/{rid(run_id)}/steer", json={"message": message, "node": node})
    typer.echo("steer queued; it takes effect at the next tool round or node transition")


@app.command()
def resume(run_id: str, action: str = typer.Option(..., "--action"),
           message: str = typer.Option("", "-m", "--message")) -> None:
    """Answer a pause: continue | approve | steer | restart_node | abort_run."""
    res = api("POST", f"/api/runs/{rid(run_id)}/resume", json={"action": action, "message": message})
    typer.echo(f"answered {res['pause_id']} with {res['action']}")


@app.command()
def stop(run_id: str) -> None:
    """abort_run; takes effect at the next tool round or node transition (immediately if waiting)."""
    res = api("POST", f"/api/runs/{rid(run_id)}/stop", json={})
    typer.echo("stopping" if res.get("stopped") else f"already {res.get('status')}")


@app.command()
def apply(run_id: str, merge: bool = typer.Option(False, "--merge"),
          patch: Path | None = typer.Option(None, "--patch"),
          new_repo: str | None = typer.Option(None, "--new-repo")) -> None:
    """Deliver a standalone run's result."""
    body = {"merge": merge, "patch": str(patch.resolve()) if patch else None, "new_repo": new_repo}
    typer.echo(json.dumps(api("POST", f"/api/runs/{rid(run_id)}/apply", json=body), indent=2))


@app.command("upgrade-runs")
def upgrade_runs(dry_run: bool = typer.Option(False, "--dry-run")) -> None:
    """List runs pending under an older workflow version and migrate them."""
    rows = api("GET" if dry_run else "POST", "/api/upgrade-runs")
    if not rows:
        typer.echo("no runs are pending under an older workflow version")
    for r in rows:
        typer.echo(f"{r['run_id']}  {r['app_version']}  node={r.get('node')}"
                   + (f"  -> {r['new_workflow_id']}" if r.get("new_workflow_id") else ""))


@memory_app.callback()
def memory_default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        memory_list()


@memory_app.command("list")
def memory_list(status_: str | None = typer.Option(None, "--status")) -> None:
    for m in api("GET", "/api/memory", params={"status": status_} if status_ else None):
        res = m.get("resolution") or {}
        typer.echo(f"#{m['id']:<5} {m['status']:<10} {m['scope']:<28} {m['signature']:<40} "
                   f"+{m['successes']}/-{m['failures']}  {res.get('action')}: {res.get('steering_message', '')[:60]}")


@memory_app.command("show")
def memory_show(memory_id: int) -> None:
    typer.echo(json.dumps(api("GET", f"/api/memory/{memory_id}"), indent=2, default=str))


@memory_app.command("retire")
def memory_retire(memory_id: int) -> None:
    api("POST", f"/api/memory/{memory_id}/retire")
    typer.echo(f"memory #{memory_id} retired")


@memory_app.command("confirm")
def memory_confirm(memory_id: int) -> None:
    api("POST", f"/api/memory/{memory_id}/confirm")
    typer.echo(f"memory #{memory_id} confirmed")


def _print_postmortem(pm: dict[str, Any]) -> None:
    typer.echo(f"post-mortem #{pm['id']} of {pm['run_id']} ({pm['trigger']}): {pm['status']}")
    if pm.get("error"):
        typer.echo(f"error: {pm['error']}")
    if pm["status"] != "done":
        return
    typer.echo(f"quality: {pm['outcome_quality']}   root cause: {pm['root_cause']}   "
               f"first bad event: #{pm.get('first_bad_event') or '-'}\n")
    typer.echo(pm.get("narrative") or "")
    for lid in pm.get("lesson_ids") or []:
        lesson = api("GET", f"/api/lessons/{lid}")
        typer.echo(f"\n  lesson #{lid} [{lesson['kind']}, {lesson['status']}] {lesson['text']}")
    for d in pm.get("dropped") or []:
        typer.echo(f"\n  dropped [{d['kind']}] {d['text'][:100]}: {d['reason']}")


@app.command()
def postmortem(run_id: str, timeout: float = typer.Option(900, help="Seconds to wait for the result")) -> None:
    """Run a post-mortem of a finished run now and print it."""
    res = api("POST", f"/api/runs/{rid(run_id)}/postmortem")
    deadline = time.monotonic() + timeout
    while True:
        pm = api("GET", f"/api/postmortems/{res['postmortem_id']}")
        if pm["status"] in ("done", "error") or time.monotonic() > deadline:
            break
        time.sleep(1)
    _print_postmortem(pm)


@lessons_app.callback()
def lessons_default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        lessons_list()


@lessons_app.command("list")
def lessons_list(status_: str | None = typer.Option(None, "--status"),
                 kind: str | None = typer.Option(None, "--kind")) -> None:
    params = {k: v for k, v in (("status", status_), ("kind", kind)) if v}
    for lsn in api("GET", "/api/lessons", params=params or None):
        target = lsn.get("target") or lsn.get("signature") or ""
        typer.echo(f"#{lsn['id']:<5} {lsn['status']:<9} {lsn['kind']:<15} x{lsn['occurrences']:<3} "
                   f"{target[:24]:<24} {lsn['text'][:80]}")


@lessons_app.command("show")
def lessons_show(lesson_id: int) -> None:
    typer.echo(json.dumps(api("GET", f"/api/lessons/{lesson_id}"), indent=2, default=str))


@lessons_app.command("accept")
def lessons_accept(lesson_id: int, merge: bool = typer.Option(
        False, "--merge", help="project_note in standalone mode: also merge the notes branch")) -> None:
    lesson = api("POST", f"/api/lessons/{lesson_id}/accept", json={"merge": merge})
    typer.echo(f"lesson #{lesson_id} accepted: {json.dumps(lesson.get('result') or {})}")


@lessons_app.command("reject")
def lessons_reject(lesson_id: int) -> None:
    api("POST", f"/api/lessons/{lesson_id}/reject")
    typer.echo(f"lesson #{lesson_id} rejected")


@lessons_app.command("edit")
def lessons_edit(lesson_id: int, text: str) -> None:
    api("POST", f"/api/lessons/{lesson_id}/edit", json={"text": text})
    typer.echo(f"lesson #{lesson_id} updated")


@app.command("prompts")
def prompts(target: str = typer.Argument(None, help="base, plan, author_acceptance, implement or review"),
            overlays_only: bool = typer.Option(False, "--overlays", help="Show only the active overlays")) -> None:
    """Print the effective prompt per target (the base text plus the active overlays), or a size summary."""
    path = "/api/prompts" + (f"?target={target}" if target else "")
    rows = api("GET", path)
    if not target:
        typer.echo(f"{'target':<18} {'overlays':>8} {'overlay chars':>13} {'total chars':>11} {'~tokens':>8}")
        for p in rows:
            typer.echo(f"{p['target']:<18} {len(p['overlays']):>8} {p['overlay_chars']:>13} {p['chars']:>11} "
                       f"{p['approx_tokens']:>8}")
        return
    for p in rows:
        if overlays_only:
            for o in p["overlays"]:
                typer.echo(f"#{o['id']}: {o['text']}")
        else:
            typer.echo(p["effective"])


@overlays_app.callback()
def overlays_default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        overlays_list()


@overlays_app.command("list")
def overlays_list() -> None:
    for o in api("GET", "/api/overlays"):
        typer.echo(f"#{o['id']:<5} {o['status']:<9} {o['target']:<18} {o['text'][:90]}")


@overlays_app.command("add")
def overlays_add(target: str, text: str) -> None:
    o = api("POST", "/api/overlays", json={"target": target, "text": text})
    typer.echo(f"overlay #{o['id']} active for {o['target']}; runs created from now on use it")


@overlays_app.command("disable")
def overlays_disable(overlay_id: int) -> None:
    api("POST", f"/api/overlays/{overlay_id}/disable")
    typer.echo(f"overlay #{overlay_id} disabled")


@overlays_app.command("enable")
def overlays_enable(overlay_id: int) -> None:
    api("POST", f"/api/overlays/{overlay_id}/enable")
    typer.echo(f"overlay #{overlay_id} enabled")


@app.command()
def calibrate() -> None:
    """Per tier and action: count, precision at the current threshold, and the threshold for the target."""
    rows = api("GET", "/api/calibration")
    if not rows:
        typer.echo("no verdicts recorded yet")
    typer.echo(f"{'tier':<5} {'action':<14} {'count':>6} {'labelled':>9} {'precision':>10} "
               f"{'threshold':>10} {'suggested':>10}")
    for r in rows:
        p = f"{r['precision']:.2f}" if r["precision"] is not None else "-"
        s = f"{r['suggested_threshold']:.2f}" if r["suggested_threshold"] is not None else "-"
        typer.echo(f"{r['tier']:<5} {r['action']:<14} {r['count']:>6} {r['labelled']:>9} {p:>10} "
                   f"{r['threshold']:>10.2f} {s:>10}")


@app.command()
def onboard(repo: str) -> None:
    """Create labels, install the webhook, protect the branch, open the onboarding PR, verify Drone scoping."""
    typer.echo(json.dumps(api("POST", "/api/forge/onboard", json={"repo": repo}), indent=2))


@forge_app.command("sync")
def forge_sync(repo: str | None = typer.Argument(None)) -> None:
    """Run a reconciler pass now."""
    typer.echo(json.dumps(api("POST", "/api/forge/sync", json={"repo": repo}), indent=2))


@forge_app.command("copy-repo")
def forge_copy_repo(
    source: str = typer.Argument(..., help="Repo to copy, as owner/name."),
    name: str = typer.Argument(..., help="Name of the new repo (same owner)."),
    ref: str = typer.Option(..., "--ref", help="Commit, branch or tag the new main starts from."),
    issues: str = typer.Option("", "--issues", help="Source issues to copy, e.g. 2-8,11. Their numbers are kept."),
    description: str = typer.Option("", "--description"),
) -> None:
    """Copy a repo for a fresh round of runs: code at --ref, labels, hooks, protection, Drone, SonarQube, issues.

    Copied issues are open and carry no factory labels; add factory/ready when you want a run. The new repo is added
    to \\[forge] repos in config.toml; restart the daemon to watch it. Safe to run again after a failure.
    """
    from factory.bootstrap import repo_copier
    from factory.config import add_forge_repo

    c = cfg()
    try:
        target = repo_copier(c, typer.echo).copy(source, name, ref, issue_numbers(issues), description)
    except Exception as exc:  # HTTP, git and setup failures: the message says which step failed
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    added = add_forge_repo(target, c.home)
    typer.echo(f"{target} {'added to' if added else 'already in'} [forge] repos in {c.home / 'config.toml'}")
    typer.echo("Restart the daemon so it watches the new repo, then label an issue factory/ready to start a run.")


def issue_numbers(spec: str) -> list[int]:
    """"2-8,11" -> [2, 3, 4, 5, 6, 7, 8, 11]."""
    out: set[int] = set()
    for part in filter(None, (p.strip() for p in spec.split(","))):
        lo, _, hi = part.partition("-")
        out.update(range(int(lo), int(hi or lo) + 1))
    return sorted(out)


@app.command()
def releases(app_name: str | None = typer.Argument(None)) -> None:
    """Deployments per environment."""
    for d in api("GET", "/api/releases", params={"app": app_name} if app_name else None):
        typer.echo(f"{d['app']:<20} {d['environment']:<8} {d['git_sha'][:12]} {d.get('digest') or '':<20} "
                   f"{d['status']:<10} PR #{d.get('pr_number') or '-'} run {d.get('run_id') or '-'}")


@incidents_app.callback()
def incidents_default(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        incidents_list()


@incidents_app.command("list")
def incidents_list() -> None:
    for i in api("GET", "/api/incidents"):
        typer.echo(f"#{i['id']:<4} {i['status']:<8} {i.get('severity') or '':<9} {i.get('repo') or '':<20} "
                   f"issue #{i.get('issue_number') or '-'} x{i['occurrences']}  run {i.get('source_run_id') or '-'}")


@incidents_app.command("show")
def incidents_show(incident_id: int) -> None:
    typer.echo(json.dumps(api("GET", f"/api/incidents/{incident_id}"), indent=2, default=str))


def _compose_file() -> Path:
    here = Path(__file__).resolve()
    for p in [Path.cwd() / "stack" / "compose.yaml", here.parents[2] / "stack" / "compose.yaml"]:
        if p.exists():
            return p
    typer.echo("error: stack/compose.yaml not found", err=True)
    raise typer.Exit(1)


@stack_app.command("up")
def stack_up() -> None:
    f = _compose_file()
    raise typer.Exit(subprocess.call(["docker", "compose", "-f", str(f), "up", "-d"]))


@stack_app.command("down")
def stack_down() -> None:
    f = _compose_file()
    raise typer.Exit(subprocess.call(["docker", "compose", "-f", str(f), "down"]))


@stack_app.command("status")
def stack_status() -> None:
    f = _compose_file()
    raise typer.Exit(subprocess.call(["docker", "compose", "-f", str(f), "ps"]))


def main() -> None:
    for stream in (sys.stdout, sys.stderr):  # the Windows console codec (cp1252) cannot encode the event glyphs
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    app()


if __name__ == "__main__":
    main()
