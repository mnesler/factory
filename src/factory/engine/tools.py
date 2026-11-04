"""codergen tools (spec Section 8.1). Each call is one DBOS step; mutating ones run in the snapshot wrapper."""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dbos import DBOS

from factory.domain.globs import matches, matches_any
from factory.domain.normalize import normalize_args, normalize_error, short_hash
from factory.domain.truncation import OUTPUT_DIR, is_truncated, truncate_output
from factory.engine.runtime import blocking, c
from factory.engine.steps import jsonable, sandbox_for, sandbox_spec, step_key
from factory.ports.sandbox import DEFAULT_TIMEOUT_MS, MAX_TIMEOUT_MS

READ_ONLY = frozenset({"read_file", "grep", "glob", "list_dir"})
MUTATING = frozenset({"write_file", "edit_file", "shell"})


class ToolError(Exception):
    pass


def resolve_path(work: Path, path: str | None) -> Path:
    p = (path or ".").strip()
    if p == "/work":
        p = "."
    elif p.startswith("/work/"):
        p = p[len("/work/"):]
    if os.path.isabs(p):
        raise ToolError(f"path {path!r} is outside /work")
    root = work.resolve()
    target = (root / p).resolve()
    if target != root and root not in target.parents:
        raise ToolError(f"path {path!r} resolves outside /work")
    return target


def rel(work: Path, p: Path) -> str:
    return p.resolve().relative_to(work.resolve()).as_posix() if p.resolve() != work.resolve() else "."


def locked_refusal(rel_path: str, lock: dict[str, Any] | None) -> str | None:
    if not lock:
        return None
    if rel_path in lock.get("paths", []) or matches_any(rel_path, lock.get("test_config", [])):
        return (f"Refused: {rel_path} is locked. It belongs to the acceptance/regression gate, and locked files "
                "are restored to their locked version before Verify, so edits to them have no effect. "
                "Change the implementation instead.")
    return None


# git subcommands that rewrite history or the branch. Factory snapshots the work tree after every tool call and owns
# the branch, so a model's own commit only misleads it later: in tsp-demo-ow M0-4 GLM 5.2 committed as "M0-4: Docker
# Compose with every service (#5)", then read that commit as finished work and ignored review for eight rounds.
_GIT_HISTORY = re.compile(
    r"(?:^|[;&|(`\s])git(?:\s+(?:-[cC]\s+\S+|--?[\w-]+(?:=\S+)?))*\s+"
    r"(commit|push|pull|rebase|reset|merge|cherry-pick|revert|am|tag|stash|switch)\b")


def git_refusal(command: str) -> str | None:
    m = _GIT_HISTORY.search(command)
    if not m:
        return None
    return (f"Refused: `git {m.group(1)}` is not allowed. Factory records your changes itself after every tool call "
            "and manages the branch, so leave the changes uncommitted in the working tree. Commits already on the "
            "branch are not proof that the work is finished.")


# ---------------------------------------------------------------- implementations (blocking)


def _list_files(run_id: str) -> list[str]:
    ws = c().workspace
    p = ws.paths(run_id)
    env = {**os.environ, "GIT_DIR": str(p.snap), "GIT_WORK_TREE": str(p.work)}
    out = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=p.work, env=env,
                         capture_output=True).stdout.decode(errors="replace")
    return [f for f in out.split("\0") if f]


def do_read_file(work: Path, args: dict[str, Any]) -> str:
    target = resolve_path(work, args["path"])
    if not target.is_file():
        raise ToolError(f"{args['path']} does not exist or is not a file")
    lines = target.read_bytes().decode(errors="replace").splitlines()
    offset = max(1, int(args.get("offset") or 1))
    limit = int(args.get("limit") or 2000)
    chunk = lines[offset - 1: offset - 1 + limit]
    width = len(str(offset + len(chunk)))
    out = "\n".join(f"{str(i).rjust(width)} | {ln}" for i, ln in enumerate(chunk, start=offset))
    if offset - 1 + limit < len(lines):
        out += f"\n[{len(lines) - (offset - 1 + limit)} more lines; use offset to read further]"
    return out or "[empty file]"


def do_write_file(work: Path, args: dict[str, Any], lock: dict[str, Any] | None) -> str:
    target = resolve_path(work, args["path"])
    refusal = locked_refusal(rel(work, target), lock)
    if refusal:
        raise ToolError(refusal)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = args["content"].encode()
    target.write_bytes(data)
    return f"Wrote {len(data)} bytes to {rel(work, target)}"


def do_edit_file(work: Path, args: dict[str, Any], lock: dict[str, Any] | None) -> str:
    target = resolve_path(work, args["path"])
    refusal = locked_refusal(rel(work, target), lock)
    if refusal:
        raise ToolError(refusal)
    if not target.is_file():
        raise ToolError(f"{args['path']} does not exist")
    text = target.read_text(errors="replace")
    old, new = args["old_string"], args["new_string"]
    count = text.count(old) if old else 0
    if count == 0:
        raise ToolError(f"old_string was not found in {args['path']}")
    if count > 1 and not args.get("replace_all"):
        raise ToolError(f"old_string occurs {count} times in {args['path']}; make it unique or set replace_all")
    text = text.replace(old, new) if args.get("replace_all") else text.replace(old, new, 1)
    target.write_text(text)
    n = count if args.get("replace_all") else 1
    return f"Replaced {n} occurrence{'s' if n != 1 else ''} in {rel(work, target)}"


def do_grep(run_id: str, work: Path, args: dict[str, Any]) -> str:
    flags = re.IGNORECASE if args.get("case_insensitive") else 0
    try:
        rx = re.compile(args["pattern"], flags)
    except re.error as exc:
        raise ToolError(f"invalid regex: {exc}") from exc
    base = resolve_path(work, args.get("path"))
    base_rel = rel(work, base)
    max_results = int(args.get("max_results") or 100)
    results: list[str] = []
    for f in _list_files(run_id):
        if base_rel != "." and f != base_rel and not f.startswith(base_rel.rstrip("/") + "/"):
            continue
        if args.get("glob_filter") and not (matches(f, args["glob_filter"])
                                            or matches(os.path.basename(f), args["glob_filter"])):
            continue
        fp = work / f
        try:
            data = fp.read_bytes()
        except OSError:
            continue
        if b"\0" in data[:8000]:
            continue
        for i, line in enumerate(data.decode(errors="replace").splitlines(), start=1):
            if rx.search(line):
                results.append(f"{f}:{i}:{line}")
                if len(results) >= max_results:
                    return "\n".join(results) + f"\n[stopped at max_results={max_results}]"
    return "\n".join(results) or "No matches."


def do_glob(run_id: str, work: Path, args: dict[str, Any]) -> str:
    base = resolve_path(work, args.get("path"))
    base_rel = rel(work, base)
    pattern = args["pattern"]
    hits = []
    for f in _list_files(run_id):
        prefix = base_rel.rstrip("/") + "/"
        sub = f if base_rel == "." else (f[len(prefix):] if f.startswith(prefix) else None)
        if sub is None:
            continue
        if matches(sub, pattern):
            with contextlib.suppress(OSError):
                hits.append((os.path.getmtime(work / f), f))
    hits.sort(key=lambda t: (-t[0], t[1]))
    return "\n".join(f for _, f in hits) or "No files matched."


def do_list_dir(work: Path, args: dict[str, Any]) -> str:
    base = resolve_path(work, args.get("path"))
    if not base.is_dir():
        raise ToolError(f"{args.get('path') or '.'} is not a directory")
    lines = []
    for entry in sorted(base.iterdir(), key=lambda e: e.name):
        kind = "dir" if entry.is_dir() else ("link" if entry.is_symlink() else "file")
        size = entry.stat().st_size if entry.is_file() else 0
        lines.append(f"{kind:4} {size:>10} {entry.name}{'/' if kind == 'dir' else ''}")
    return "\n".join(lines) or "[empty directory]"


def save_full_output(work: Path, node_id: str, seq: int, text: str) -> str:
    """Keep the whole output where the model can read it back; returns its path relative to the work tree."""
    name = f"{OUTPUT_DIR}/{re.sub(r'[^A-Za-z0-9_.-]', '_', node_id)}-{seq}.txt"
    target = work / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    return name


def change_digest(paths: list[str], limit: int = 5) -> str:
    if not paths:
        return "[no files changed]"
    shown = ", ".join(paths[:limit]) + (f" and {len(paths) - limit} more" if len(paths) > limit else "")
    return f"[changed: {shown}]"


def paths_touched(tool: str, args: dict[str, Any], output: str) -> list[str]:
    if tool in ("read_file", "write_file", "edit_file"):
        return [args.get("path", "")]
    if tool in ("list_dir", "glob", "grep"):
        return [f"{tool}:{args.get('path') or '.'}:{args.get('pattern', '')}"]
    return []


# ---------------------------------------------------------------- the step wrapper


async def _run_tool(run_id: str, node_id: str, base_sha: str, tool: str, args: dict[str, Any],
                    lock: dict[str, Any] | None, seq: int) -> dict[str, Any]:
    cont = c()
    ws = cont.workspace
    work = ws.paths(run_id).work
    excl = cont.config.sandbox.clean_exclude
    await blocking(ws.restore, run_id, base_sha, excl)  # Section 6.3: re-execution is idempotent
    error: str | None = None
    exit_code: int | None = None
    duration_ms: int | None = None
    try:
        if tool == "read_file":
            full = await blocking(do_read_file, work, args)
        elif tool == "write_file":
            full = await blocking(do_write_file, work, args, lock)
        elif tool == "edit_file":
            full = await blocking(do_edit_file, work, args, lock)
        elif tool == "grep":
            full = await blocking(do_grep, run_id, work, args)
        elif tool == "glob":
            full = await blocking(do_glob, run_id, work, args)
        elif tool == "list_dir":
            full = await blocking(do_list_dir, work, args)
        elif tool == "shell":
            if refusal := git_refusal(str(args.get("command", ""))):
                raise ToolError(refusal)
            run = jsonable(await blocking(cont.storage.runs.get, run_id))
            timeout = min(int(args.get("timeout_ms") or DEFAULT_TIMEOUT_MS), MAX_TIMEOUT_MS)
            res = await sandbox_for(run).exec(sandbox_spec(run), args["command"], timeout)
            exit_code, duration_ms = res.exit_code, res.duration_ms
            full = f"{res.output}\n[exit code: {res.exit_code}, duration: {res.duration_ms} ms]"
            if res.exit_code != 0:
                error = res.output
        else:
            raise ToolError(f"unknown tool {tool}")
    except ToolError as exc:
        error = str(exc)
        full = f"Error: {exc}"
    sha = base_sha
    if tool in MUTATING:
        sha = await blocking(ws.snapshot, run_id, base_sha, f"{node_id}:{seq}")
    saved_as = (await blocking(save_full_output, work, node_id, seq, full)
                if tool in ("shell", "grep") and is_truncated(tool, full) else None)
    text = truncate_output(tool, full, saved_as)
    if tool == "shell":
        text += "\n" + change_digest(await blocking(ws.changed_paths, run_id, base_sha, sha))
    blob = await blocking(cont.storage.blobs.put, full.encode()) if len(full) != len(text) else None
    payload = {
        "tool": tool, "args": _display_args(tool, args), "output": text, "blob": blob, "sha": sha,
        "base_sha": base_sha, "error": bool(error), "exit_code": exit_code, "duration_ms": duration_ms,
        "seq": seq,
    }
    await blocking(cont.storage.events.append, run_id, node_id, "tool_call", payload, step_key())
    return {
        "text": text, "sha": sha, "changed": sha != base_sha,
        "error_fp": normalize_error(error) if error else None,
        "args_hash": short_hash(normalize_args({"tool": tool, **args})),
        "paths": paths_touched(tool, args, text),
    }


def _display_args(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    for key in ("content", "old_string", "new_string"):
        if isinstance(out.get(key), str) and len(out[key]) > 2000:
            out[key] = out[key][:2000] + f"... [{len(args[key])} chars]"
    return out


def _make_step(tool: str) -> Callable[..., Any]:
    async def tool_step(run_id: str, node_id: str, base_sha: str, args: dict[str, Any],
                        lock: dict[str, Any] | None, seq: int) -> dict[str, Any]:
        return await _run_tool(run_id, node_id, base_sha, tool, args, lock, seq)

    tool_step.__name__ = f"tool_{tool}"
    tool_step.__qualname__ = f"tool_{tool}"
    return DBOS.step(name=f"tool_{tool}")(tool_step)


TOOL_STEPS: dict[str, Callable[..., Any]] = {t: _make_step(t) for t in sorted(READ_ONLY | MUTATING)}
