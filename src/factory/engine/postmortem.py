"""Post-mortems, lessons and prompt overlays (spec Sections 12.3-12.5)."""

from __future__ import annotations

import logging
import os
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dbos import DBOS, SetWorkflowID

from factory.config import parse_duration
from factory.domain.gate import VERIFY_TOML, acceptance_path
from factory.domain.postmortem import (
    NOTES_FILE,
    OVERLAY_TARGETS,
    PostMortem,
    add_note,
    build_pack,
    fence,
    lesson_key,
    lesson_scope,
    postmortem_key,
    run_end_trigger,
    run_stats,
    validate_lessons,
)
from factory.domain.prompts import POSTMORTEM_PROMPT
from factory.engine import memory as mem
from factory.engine.runtime import blocking, c, queue
from factory.engine.service import ServiceError
from factory.engine.steps import jsonable, step_key
from factory.telemetry import POSTMORTEMS

log = logging.getLogger("factory.postmortem")

FINISHED = ("succeeded", "failed", "stopped")
MAX_EVENTS = 200_000
MAX_LESSONS_IN_PACK = 60


LessonError = ServiceError


def _agent():
    from factory.engine.judges import _judge_agent

    return _judge_agent("postmortem", "postmortem", PostMortem, POSTMORTEM_PROMPT)


POSTMORTEM_AGENT = _agent()


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------- the sweep (Section 12.3)


def find_due() -> list[dict[str, Any]]:
    """Blocking. Records a decision for every newly finished run and linked incident; returns pending rows."""
    cont = c()
    cfg = cont.config.postmortem
    storage = cont.storage
    if not cfg.enabled:
        return []
    since = _now() - timedelta(seconds=parse_duration(cfg.lookback))
    for run in storage.runs.list(limit=1000):
        finished = run.get("finished_at")
        if run["status"] not in FINISHED or finished is None or finished < since:
            continue
        key = postmortem_key(run["id"], "failed")
        if storage.postmortems.find(key):
            continue
        stats = run_stats(run, storage.events.list(run["id"], 0, MAX_EVENTS))
        trigger = run_end_trigger(run["status"], stats, cfg.triggers, cfg.costly_verifies, cfg.costly_tokens)
        storage.postmortems.insert({"run_id": run["id"], "trigger": trigger or "none",
                                    "status": "pending" if trigger else "skipped"}, key)
    if "escaped_defect" in cfg.triggers:
        for inc in storage.incidents.list():
            rid = inc.get("source_run_id")
            if not rid or storage.runs.get(rid) is None:
                continue
            key = postmortem_key(rid, "escaped_defect", str(inc["id"]))
            if not storage.postmortems.find(key):
                storage.postmortems.insert({"run_id": rid, "trigger": "escaped_defect", "incident_id": inc["id"],
                                            "status": "pending"}, key)
    return [{"id": p["id"], "run_id": p["run_id"]} for p in storage.postmortems.list(status="pending")]


@DBOS.step()
async def sweep_due() -> list[dict[str, Any]]:
    return jsonable(await blocking(find_due))


async def _enqueue(postmortem_id: int, run_id: str) -> Any:
    aux = await queue("aux")
    with SetWorkflowID(f"{run_id}/postmortem/{postmortem_id}"):
        return await aux.enqueue_async(postmortem_workflow, postmortem_id)


async def sweep_once() -> list[int]:
    """A pending row whose workflow was never started (a crash mid-sweep) is enqueued by the next sweep; the
    workflow ID makes enqueueing a started one a no-op."""
    due = await sweep_due()
    for d in due:
        await _enqueue(d["id"], d["run_id"])
    return [d["id"] for d in due]


@DBOS.workflow()
async def postmortem_sweep_scheduled(scheduled_at: datetime, context: Any) -> None:
    await sweep_once()


@DBOS.workflow()
async def postmortem_sweep_now(reason: str) -> list[int]:
    return await sweep_once()


async def request_postmortem(run_id: str) -> dict[str, Any]:
    """`factory postmortem RUN_ID`: trigger `manual`, at any time."""
    cont = c()
    run = await blocking(cont.storage.runs.get, run_id)
    if run is None:
        raise LessonError(f"no run {run_id!r}", 404)
    if run["status"] not in FINISHED:
        raise LessonError(f"run {run_id} has not finished (status {run['status']})", 409)
    key = postmortem_key(run_id, "manual", _now().strftime("%Y%m%dT%H%M%S%f"))
    res = await blocking(cont.storage.postmortems.insert,
                         {"run_id": run_id, "trigger": "manual", "status": "pending"}, key)
    await _enqueue(res.id, run_id)
    return {"postmortem_id": res.id, "run_id": run_id}


# ---------------------------------------------------------------- the workflow


def _read(run_id: str, sha: str | None, path: str) -> str:
    if not sha:
        return ""
    try:
        data = c().workspace.read_at(run_id, sha, path)
    except Exception:
        return ""
    return data.decode(errors="replace") if data else ""


def _lesson_line(lesson: dict[str, Any]) -> str:
    extra = f", target {lesson['target']}" if lesson.get("target") else ""
    extra += f", signature {lesson['signature']}" if lesson.get("signature") else ""
    return (f"L{lesson['id']} [{lesson['kind']}, {lesson['status']}, seen in {lesson['occurrences']} run(s){extra}]: "
            f"{fence(lesson['text'], 1500)}")


def gather(postmortem_id: int) -> dict[str, Any]:
    """Blocking. Everything the judgment needs, and everything validation checks it against."""
    cont = c()
    storage = cont.storage
    pm = storage.postmortems.get(postmortem_id)
    if pm is None:
        raise RuntimeError(f"no post-mortem {postmortem_id}")
    run = storage.runs.get(pm["run_id"])
    opts = run.get("options") or {}
    scope = opts.get("scope", "global")
    events = storage.events.list(run["id"], 0, MAX_EVENTS)
    tripped = {w["signature"]: w["signal"] for w in storage.watchdog.list(run["id"])}
    forge_run = storage.forge_runs.get(run["id"]) if run["mode"] == "forge" else None
    repo = (forge_run or {}).get("repo") or run.get("repo_path")
    lock_sha = run.get("lock_sha")
    key = opts.get("acceptance_key") or run["id"]
    listed = storage.lessons.list(scope=scope)[:MAX_LESSONS_IN_PACK]
    listed += [lsn for lsn in storage.lessons.list(kind="factory_change")
               if lsn["scope"] != scope][:MAX_LESSONS_IN_PACK]
    changed: list[str] = []
    if run.get("base_sha") and run.get("head_sha"):
        try:
            changed = cont.workspace.changed_paths(run["id"], run["base_sha"], run["head_sha"])
        except Exception:
            changed = []
    def repo_file(sha: str | None, path: str) -> str:
        text = _read(run["id"], sha, path)
        return fence(text, 8000) if text else ""

    # Repository files and earlier model output are untrusted; overlays were accepted by a human.
    context: dict[str, Any] = {
        "Trigger": pm["trigger"],
        "Locked verify.toml": repo_file(lock_sha, VERIFY_TOML),
        "Acceptance map": repo_file(lock_sha, acceptance_path(key)),
        "Project notes (.factory/notes.md at the base)": repo_file(run.get("base_sha"), NOTES_FILE),
        "Prompt overlays this run used": "\n".join(f"O{o['id']} [{o['target']}]: {o['text']}"
                                                   for o in opts.get("overlays") or []),
        "Changed files": fence(f"{len(changed)}: " + ", ".join(changed[:60]), 4000) if changed else "",
        "Lessons already recorded (id, kind, status)": "\n".join(_lesson_line(lsn) for lsn in listed),
    }
    if pm.get("incident_id"):
        inc = storage.incidents.get(pm["incident_id"]) or {}
        context["Escaped defect (incident report)"] = fence(inc.get("report") or inc.get("alert") or "", 8000)
    pack = build_pack(run, events, context)
    return {
        "postmortem_id": postmortem_id, "run_id": run["id"], "trigger": pm["trigger"], "scope": scope,
        "repo": repo, "prompt": pack.text, "event_ids": sorted(pack.event_ids), "tripped": tripped,
        "listed_ids": [lsn["id"] for lsn in listed],
    }


@DBOS.step()
async def load_postmortem_input(postmortem_id: int) -> dict[str, Any]:
    return jsonable(await blocking(gather, postmortem_id))


def record(inp: dict[str, Any], output: dict[str, Any], model_used: str, key: str) -> dict[str, Any]:
    """Blocking. Validate, deduplicate and store the lessons; apply memory lessons (Section 12.4)."""
    storage = c().storage
    pm = PostMortem.model_validate(output)
    event_ids = set(inp["event_ids"])
    kept, dropped = validate_lessons(pm.lessons, event_ids, inp["tripped"], set(inp["listed_ids"]))
    run_id, project_scope = inp["run_id"], inp["scope"]
    lesson_ids: list[int] = []
    for i, lesson in enumerate(kept):
        scope = lesson_scope(lesson.kind, project_scope)
        target = lesson.target if lesson.kind == "factory_change" else (
            lesson.signature if lesson.kind == "memory" else None)
        lkey = lesson_key(lesson.kind, scope, target, lesson.text)
        existing = storage.lessons.get(lesson.same_as) if lesson.same_as else None
        if existing is None or existing["kind"] != lesson.kind:
            existing = storage.lessons.find_by_key(lkey)
        if existing is not None:
            storage.lessons.add_occurrence(existing["id"], run_id, lesson.evidence)
            lesson_ids.append(existing["id"])
            continue
        row = {
            "kind": lesson.kind, "scope": scope, "repo": inp["repo"] if lesson.kind != "factory_change" else None,
            "target": target if lesson.kind == "factory_change" else None, "text": lesson.text.strip(),
            "key": lkey, "status": "applied" if lesson.kind == "memory" else "proposed", "occurrences": 1,
            "run_ids": [run_id], "evidence": lesson.evidence, "signature": lesson.signature,
            "action": lesson.action, "result": None,
        }
        res = storage.lessons.insert(row, f"{key}:lesson:{i}")
        if lesson.kind == "memory" and res.inserted:
            memory_id = mem.record_candidate(
                project_scope, inp["tripped"][lesson.signature], lesson.signature,
                {"action": lesson.action, "steering_message": lesson.text.strip()}, "postmortem", run_id, None,
                lesson.text, f"{key}:memory:{i}")
            storage.lessons.update(res.id, {"result": {"memory_id": memory_id}})
        lesson_ids.append(res.id)
    first_bad = pm.first_bad_event if pm.first_bad_event in event_ids else None
    fields = {
        "status": "done", "outcome_quality": pm.outcome_quality, "root_cause": pm.root_cause,
        "first_bad_event": first_bad, "narrative": pm.narrative, "lesson_ids": lesson_ids,
        "dropped": [d.to_dict() for d in dropped], "model_used": model_used, "finished_at": _now(),
    }
    storage.postmortems.update(inp["postmortem_id"], fields, f"{key}:done")
    return jsonable({"postmortem_id": inp["postmortem_id"], "lesson_ids": lesson_ids,
                     "dropped": fields["dropped"]})


@DBOS.step()
async def record_postmortem(inp: dict[str, Any], output: dict[str, Any], model_used: str) -> dict[str, Any]:
    POSTMORTEMS.add(1, {"status": "done"})
    return await blocking(record, inp, output, model_used, step_key())


@DBOS.step()
async def mark_error(postmortem_id: int, error: str) -> None:
    POSTMORTEMS.add(1, {"status": "error"})
    await blocking(c().storage.postmortems.update, postmortem_id,
                   {"status": "error", "error": error[:4000], "finished_at": _now()}, step_key())


@DBOS.workflow()
async def postmortem_workflow(postmortem_id: int) -> dict[str, Any]:
    """Never touches the run it examines (Section 12.3)."""
    inp = await load_postmortem_input(postmortem_id)
    try:
        result = await POSTMORTEM_AGENT.run(inp["prompt"])
    except Exception as exc:
        log.warning("post-mortem %s failed: %s", postmortem_id, exc)
        await mark_error(postmortem_id, f"{type(exc).__name__}: {exc}")
        return {"postmortem_id": postmortem_id, "error": str(exc)}
    return await record_postmortem(inp, result.output.model_dump(mode="json"), c().models.model_name("postmortem"))


# ---------------------------------------------------------------- lesson decisions (Section 12.4)


def _git(args: list[str], cwd: Path, env: dict[str, str] | None = None, stdin: str | None = None) -> str:
    full = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    full.update(env or {})
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, env=full, input=stdin)
    if proc.returncode != 0:
        raise LessonError(f"git {args[0]} failed: {proc.stderr.strip() or proc.stdout.strip()}", 409)
    return proc.stdout.strip()


def commit_note_branch(repo: Path, start: str, branch: str, lesson_id: int, text: str) -> dict[str, Any]:
    """A commit adding the note on `branch`, made with plumbing: the working tree and index are untouched."""
    if _branch_exists(repo, branch):
        return {"branch": branch, "sha": _git(["rev-parse", f"refs/heads/{branch}"], repo)}
    base = _git(["rev-parse", "--verify", f"{start}^{{commit}}"], repo)
    try:
        existing = _git(["show", f"{base}:{NOTES_FILE}"], repo)
    except LessonError:
        existing = None
    content = add_note(existing, lesson_id, text)
    if content is None:
        return {"branch": None, "already_present": True}
    blob = _git(["hash-object", "-w", "--stdin"], repo, stdin=content)
    ident = {"GIT_AUTHOR_NAME": "Factory", "GIT_AUTHOR_EMAIL": "factory@localhost",
             "GIT_COMMITTER_NAME": "Factory", "GIT_COMMITTER_EMAIL": "factory@localhost"}
    with tempfile.TemporaryDirectory() as tmp:
        env = {**ident, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(["read-tree", base], repo, env)
        _git(["update-index", "--add", "--cacheinfo", f"100644,{blob},{NOTES_FILE}"], repo, env)
        tree = _git(["write-tree"], repo, env)
        sha = _git(["commit-tree", tree, "-p", base, "-m", f"Factory: add lesson {lesson_id} to {NOTES_FILE}"],
                   repo, env)
    _git(["update-ref", f"refs/heads/{branch}", sha, ""], repo)
    return {"branch": branch, "sha": sha}


def _branch_exists(repo: Path, branch: str) -> bool:
    full = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return subprocess.run(["git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}"], cwd=repo,
                          capture_output=True, env=full).returncode == 0


def merge_note_branch(repo: Path, start: str, branch: str) -> None:
    if _git(["status", "--porcelain", "--untracked-files=no"], repo):
        raise LessonError(f"{repo} has uncommitted changes; commit or stash them first", 409)
    if _git(["rev-parse", "--abbrev-ref", "HEAD"], repo) != start:
        _git(["checkout", "-q", start], repo)
    try:
        _git(["-c", "user.name=Factory", "-c", "user.email=factory@localhost", "merge", "--no-edit", branch], repo)
    except LessonError:
        subprocess.run(["git", "merge", "--abort"], cwd=repo, capture_output=True)
        raise


def _source_run(lesson: dict[str, Any]) -> dict[str, Any] | None:
    for rid in reversed(lesson.get("run_ids") or []):
        run = c().storage.runs.get(rid)
        if run is not None:
            return run
    return None


def _accept_note(lesson: dict[str, Any], merge: bool) -> dict[str, Any]:
    cont = c()
    repo = lesson.get("repo")
    if not repo:
        raise LessonError("this lesson has no repository to add the note to", 409)
    branch = f"factory/notes/{lesson['id']}"
    if cont.config.forge_mode and cont.forge is not None and "/" in repo and not Path(repo).is_absolute():
        forge = cont.forge
        base = forge.default_branch(repo)
        content = add_note(forge.get_file(repo, NOTES_FILE, base), lesson["id"], lesson["text"])
        if content is None:
            return {"already_present": True}
        body = (f"Adds a lesson from a Factory post-mortem to `{NOTES_FILE}`:\n\n> {lesson['text']}\n\n"
                f"Source runs: {', '.join(lesson.get('run_ids') or [])}")
        pr = forge.open_files_pr(repo, branch, f"Factory: add a note for agents (lesson {lesson['id']})", body,
                                 {NOTES_FILE: content})
        return {"pr": pr.number, "branch": branch}
    path = Path(repo)
    if not (path / ".git").exists():
        raise LessonError(f"{repo} is not a local git repository", 409)
    run = _source_run(lesson) or {}
    start = ((run.get("options") or {}).get("start_branch")) or _git(["rev-parse", "--abbrev-ref", "HEAD"], path)
    result = commit_note_branch(path, start, branch, lesson["id"], lesson["text"])
    if merge and result.get("branch"):
        merge_note_branch(path, start, branch)
        result["merged_into"] = start
    return result


def accept_lesson(lesson_id: int, user: str = "", merge: bool = False) -> dict[str, Any]:
    """Blocking. Only a human accepts a lesson; accepting twice returns the first result."""
    cont = c()
    storage = cont.storage
    lesson = storage.lessons.get(lesson_id)
    if lesson is None:
        raise LessonError(f"no lesson {lesson_id}", 404)
    if lesson["status"] == "accepted":
        result = dict(lesson.get("result") or {})
        if merge and lesson["kind"] == "project_note" and result.get("branch") and not result.get("merged_into"):
            run = _source_run(lesson) or {}
            start = (run.get("options") or {}).get("start_branch") or "HEAD"
            merge_note_branch(Path(lesson["repo"]), start, result["branch"])
            result["merged_into"] = start
            storage.lessons.update(lesson_id, {"result": result})
        return {**lesson, "result": result}
    if lesson["status"] != "proposed":
        raise LessonError(f"lesson {lesson_id} is {lesson['status']}; only proposed lessons can be accepted", 409)
    kind = lesson["kind"]
    if kind == "project_note":
        result = _accept_note(lesson, merge)
    elif kind == "factory_change":
        if lesson.get("target") not in OVERLAY_TARGETS:
            raise LessonError(f"lesson {lesson_id} has no valid overlay target", 409)
        res = storage.overlays.insert({"target": lesson["target"], "text": lesson["text"], "status": "active",
                                       "lesson_id": lesson_id}, f"overlay:lesson:{lesson_id}")
        result = {"overlay_id": res.id}
    else:
        result = {}
    storage.lessons.update(lesson_id, {"status": "accepted", "result": result, "decided_at": _now(),
                                       "decided_by": user or "local"})
    return storage.lessons.get(lesson_id) or {}


def reject_lesson(lesson_id: int, user: str = "") -> dict[str, Any]:
    storage = c().storage
    lesson = storage.lessons.get(lesson_id)
    if lesson is None:
        raise LessonError(f"no lesson {lesson_id}", 404)
    if lesson["status"] == "accepted":
        raise LessonError(f"lesson {lesson_id} is already accepted; disable its overlay or edit the notes instead",
                          409)
    if lesson["kind"] == "memory":
        memory_id = (lesson.get("result") or {}).get("memory_id")
        row = storage.memory.get(memory_id) if memory_id else None
        if row is not None and row["status"] == "candidate" and row.get("source_run_id") in lesson["run_ids"]:
            mem.set_status(memory_id, "retired")
    storage.lessons.update(lesson_id, {"status": "rejected", "decided_at": _now(), "decided_by": user or "local"})
    return storage.lessons.get(lesson_id) or {}


def edit_lesson(lesson_id: int, text: str) -> dict[str, Any]:
    storage = c().storage
    lesson = storage.lessons.get(lesson_id)
    if lesson is None:
        raise LessonError(f"no lesson {lesson_id}", 404)
    if lesson["status"] != "proposed":
        raise LessonError("only proposed lessons can be edited", 409)
    if not text.strip():
        raise LessonError("the text cannot be empty")
    storage.lessons.update(lesson_id, {"text": text.strip()})
    return storage.lessons.get(lesson_id) or {}


# ---------------------------------------------------------------- overlays (Section 12.5)


def add_overlay(target: str, text: str) -> dict[str, Any]:
    if target not in OVERLAY_TARGETS:
        raise LessonError(f"unknown target {target!r}; one of {', '.join(OVERLAY_TARGETS)}")
    if not text.strip():
        raise LessonError("the text cannot be empty")
    storage = c().storage
    res = storage.overlays.insert({"target": target, "text": text.strip(), "status": "active"},
                                  f"overlay:manual:{_now().isoformat()}:{os.urandom(4).hex()}")
    return storage.overlays.get(res.id) or {}


def set_overlay_status(overlay_id: int, status: str) -> dict[str, Any]:
    storage = c().storage
    if storage.overlays.get(overlay_id) is None:
        raise LessonError(f"no overlay {overlay_id}", 404)
    storage.overlays.update(overlay_id, {"status": status,
                                         "disabled_at": _now() if status == "disabled" else None})
    return storage.overlays.get(overlay_id) or {}
