"""The locked gate as DBOS steps: record_lock, CheckRed, Verify, Seal (spec Sections 9.4-9.7, 9.11)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from dbos import DBOS

from factory.config import parse_duration
from factory.domain.gate import (
    VERIFY_TOML,
    Baseline,
    CommandResult,
    GateError,
    Lock,
    VerifyConfig,
    absent_overlay_paths,
    acceptance_path,
    classify_check_red,
    compute_lock,
    environment_failure,
    evaluate_verify,
    make_baseline,
    parse_acceptance,
    parse_junit,
    parse_junit_failures,
    parse_junit_skips,
    parse_verify_toml,
)
from factory.domain.truncation import truncate_output
from factory.engine.runtime import blocking, c
from factory.engine.steps import jsonable, sandbox_for, sandbox_spec, step_key


def lock_dict(lock: Lock) -> dict[str, Any]:
    d = lock.model_dump()
    d["paths"] = lock.paths
    return d


def lock_from(d: dict[str, Any] | None) -> Lock | None:
    if not d:
        return None
    return Lock.model_validate({k: v for k, v in d.items() if k != "paths"})


def _read_text(run_id: str, sha: str, path: str) -> str | None:
    data = c().workspace.read_at(run_id, sha, path)
    return data.decode(errors="replace") if data is not None else None


def make_writable(root: Path) -> None:
    """Python 3.14 from Homebrew copies the venv's activate scripts read-only, so `python3 -m venv .venv` over an
    existing venv dies with Permission denied on every Verify after the first (tsp-demo-mixed 38+1)."""
    if not root.is_dir():
        return
    for path in [root, *root.rglob("*")]:
        if not path.is_symlink():
            path.chmod(path.stat().st_mode | 0o200)


VENV_ON_PATH = '[ -d .venv/bin ] && export PATH="$PWD/.venv/bin:$PATH"; '


def with_venv(cmd: Any) -> str:
    """A check runs in the project's own virtualenv when it has one, so `ruff check .` finds the ruff that deps
    installed (tsp-demo-mixed 38+1). The build command that creates the venv runs as written."""
    return cmd.run if cmd.kind == "build" else VENV_ON_PATH + cmd.run


async def run_commands(run: dict[str, Any], cfg: VerifyConfig, label: str) -> list[CommandResult]:
    """Run every verify.toml command in the sandbox against the current working tree."""
    cont = c()
    work = cont.workspace.paths(run["id"]).work
    sandbox = sandbox_for(run)
    spec = sandbox_spec(run)
    results = []
    await blocking(make_writable, work / ".venv")
    for cmd in cfg.commands:
        if cmd.report:
            rp = work / cmd.report
            if rp.is_file():
                rp.unlink()
        timeout_ms = cmd.timeout_ms
        if cmd.kind == "test":
            timeout_ms = max(timeout_ms, int(parse_duration(cont.config.gate.command_timeout) * 1000))
        res = await sandbox.exec(spec, with_venv(cmd), timeout_ms)
        report = skips = failures = None
        if cmd.kind == "test" and cmd.report:
            rp = work / cmd.report
            if rp.is_file():
                try:
                    text = rp.read_text(errors="replace")
                    report, skips, failures = parse_junit(text), parse_junit_skips(text), parse_junit_failures(text)
                except Exception:
                    report = skips = failures = None
        results.append(CommandResult(cmd.name, cmd.kind, res.exit_code, truncate_output("shell", res.output),
                                     report, skips, failures))
    return results


def _baseline_cache_file(run: dict[str, Any], base_sha: str, verify_text: str | None) -> Path:
    spec = sandbox_spec(run)
    backend = (run.get("options") or {}).get("sandbox") or c().config.sandbox.backend
    key = hashlib.sha256(json.dumps([base_sha, verify_text or "", backend, spec.image]).encode()).hexdigest()
    return c().config.home / "cache" / "baseline" / f"{key}.json"


def _load_results(path: Path) -> list[CommandResult] | None:
    try:
        return [CommandResult(**d) for d in json.loads(path.read_text())]
    except (OSError, ValueError, TypeError):
        return None


def _save_results(path: Path, results: list[CommandResult]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([r.to_dict() for r in results]))
    tmp.replace(path)


def _cacheable(results: list[CommandResult]) -> bool:
    """A run the environment broke, or a test command that left no report (a timeout, a crash), is not kept: fixing
    the environment changes the answer."""
    return not any(environment_failure(r.exit_code, r.output) or (r.kind == "test" and r.report is None)
                   for r in results)


async def baseline_results(run: dict[str, Any], base_sha: str, verify_text: str | None,
                           cfg: VerifyConfig) -> list[CommandResult]:
    """The verify.toml commands at the base SHA, with verify.toml taken from lock_sha; from the cache when an earlier
    run already ran them against the same base."""
    cont = c()
    path = _baseline_cache_file(run, base_sha, verify_text)
    if cont.config.gate.baseline_cache and (cached := await blocking(_load_results, path)) is not None:
        return cached
    await blocking(cont.workspace.restore, run["id"], base_sha, cont.config.sandbox.clean_exclude)
    work = cont.workspace.paths(run["id"]).work
    (work / ".factory").mkdir(exist_ok=True)
    (work / VERIFY_TOML).write_text(verify_text or "")
    results = await run_commands(run, cfg, "baseline")
    if cont.config.gate.baseline_cache and _cacheable(results):
        await blocking(_save_results, path, results)
    return results


@DBOS.step()
async def record_lock(run_id: str, base_sha: str, sha: str, key: str) -> dict[str, Any]:
    cont = c()
    ws = cont.workspace
    base_files = await blocking(ws.files_at, run_id, base_sha)
    changed = await blocking(ws.changed_paths, run_id, base_sha, sha)
    text = await blocking(_read_text, run_id, sha, VERIFY_TOML)
    try:
        cfg = parse_verify_toml(text)
    except GateError:
        cfg = VerifyConfig()
    lock = compute_lock(key=key, base_sha=base_sha, lock_sha=sha, base_files=base_files, changed_paths=changed,
                        verify_cfg=cfg)
    d = lock_dict(lock)
    await blocking(cont.storage.runs.update, run_id, {"lock_sha": sha}, step_key("run"))
    await blocking(cont.storage.events.append, run_id, "AuthorAcceptance", "lock", d, step_key("event"))
    return d


@DBOS.step()
async def check_red(run_id: str, base_sha: str, lock_d: dict[str, Any], criteria: list[str]) -> dict[str, Any]:
    cont = c()
    ws = cont.workspace
    lock = lock_from(lock_d)
    assert lock is not None
    run = jsonable(await blocking(cont.storage.runs.get, run_id))
    excl = cont.config.sandbox.clean_exclude
    verify_text = await blocking(_read_text, run_id, lock.lock_sha, VERIFY_TOML)
    mapping_text = await blocking(_read_text, run_id, lock.lock_sha, acceptance_path(lock.key))
    try:
        cfg = parse_verify_toml(verify_text)
        mapping = parse_acceptance(mapping_text)
    except GateError as exc:
        out = {"result": "invalid", "invalid": [str(exc)], "passing": [], "baseline": Baseline().model_dump()}
        await blocking(cont.storage.events.append, run_id, "CheckRed", "check_red", out, step_key())
        return out
    acc_ids = sorted({t for ts in mapping.values() for t in ts})

    # 1. Baseline at the base SHA, with verify.toml taken from lock_sha.
    base_results = await baseline_results(run, base_sha, verify_text, cfg)
    baseline = make_baseline(base_results, acc_ids, lock.acceptance)

    # 3. The acceptance tests at lock_sha, which has no implementation.
    await blocking(ws.restore, run_id, lock.lock_sha, excl)
    results = await run_commands(run, cfg, "checkred")
    await blocking(ws.restore, run_id, lock.lock_sha, excl)
    classified = classify_check_red(mapping, criteria, results, lock.acceptance)
    out = {
        "result": classified.result, "passing": classified.passing, "invalid": classified.invalid,
        "skipped": classified.skipped,
        "baseline": baseline.model_dump(), "baseline_failing": baseline.failing_commands(),
        "commands": [{"name": r.name, "exit_code": r.exit_code, "output": r.output[-3000:]} for r in results],
        "baseline_commands": [{"name": r.name, "exit_code": r.exit_code, "output": r.output[-3000:]}
                              for r in base_results if r.exit_code != 0],
    }
    await blocking(cont.storage.events.append, run_id, "CheckRed", "check_red", out, step_key())
    return out


@DBOS.step()
async def verify(run_id: str, node_id: str, sha: str, lock_d: dict[str, Any] | None, baseline_d: dict[str, Any] | None,
                 tolerated: list[str]) -> dict[str, Any]:
    cont = c()
    ws = cont.workspace
    excl = cont.config.sandbox.clean_exclude
    run = jsonable(await blocking(cont.storage.runs.get, run_id))
    lock = lock_from(lock_d)
    await blocking(ws.restore, run_id, sha, excl)
    tamper: list[str] = []
    mapping: dict[str, list[str]] = {}
    if lock is not None:
        files_now = await blocking(ws.files_at, run_id, sha)
        files_lock = await blocking(ws.files_at, run_id, lock.lock_sha)
        absent = absent_overlay_paths(lock, files_now, files_lock)
        await blocking(ws.overlay, run_id, lock.lock_sha, lock.paths, absent)
        at_sha = await blocking(ws.blobs_at, run_id, sha, lock.paths + absent)
        at_lock = await blocking(ws.blobs_at, run_id, lock.lock_sha, lock.paths + absent)
        tamper = sorted(p for p in set(lock.paths) | set(absent) if at_sha.get(p) != at_lock.get(p))
        verify_text = await blocking(_read_text, run_id, lock.lock_sha, VERIFY_TOML)
        try:
            mapping = parse_acceptance(await blocking(_read_text, run_id, lock.lock_sha, acceptance_path(lock.key)))
        except GateError:
            mapping = {}
    else:
        verify_text = await blocking(_read_text, run_id, sha, VERIFY_TOML)
    try:
        cfg = parse_verify_toml(verify_text)
    except GateError as exc:
        await blocking(ws.restore, run_id, sha, excl)
        out = {"ok": False, "failures": [{"kind": "config", "id": "verify.toml", "output": str(exc)}],
               "failing_ids": ["config:verify.toml"], "tamper": tamper, "sha": sha}
        await blocking(cont.storage.events.append, run_id, node_id, "verify", out, step_key())
        return out
    results = await run_commands(run, cfg, "verify")
    await blocking(ws.restore, run_id, sha, excl)  # the overlay is not committed
    baseline = Baseline.model_validate(baseline_d or {})
    if lock is None:
        # Hand-authored graph without a lock: every test is held to "pass".
        from factory.domain.gate import collect_tests

        mapping = {"all": sorted(collect_tests(results))} if collect_tests(results) else {}
    res = evaluate_verify(results, mapping, baseline, tolerated)
    out = {"ok": res.ok, "failures": res.failures, "failing_ids": res.failing_ids, "tamper": tamper, "sha": sha,
           "commands": [{"name": r.name, "kind": r.kind, "exit_code": r.exit_code} for r in results]}
    await blocking(cont.storage.events.append, run_id, node_id, "verify", out, step_key())
    return out


@DBOS.step()
async def seal(run_id: str, verify_sha: str, lock_d: dict[str, Any] | None) -> dict[str, Any]:
    cont = c()
    ws = cont.workspace
    excl = cont.config.sandbox.clean_exclude
    lock = lock_from(lock_d)
    await blocking(ws.restore, run_id, verify_sha, excl)
    sealed = verify_sha
    if lock is not None:
        files_now = await blocking(ws.files_at, run_id, verify_sha)
        files_lock = await blocking(ws.files_at, run_id, lock.lock_sha)
        absent = absent_overlay_paths(lock, files_now, files_lock)
        await blocking(ws.overlay, run_id, lock.lock_sha, lock.paths, absent)
        sealed = await blocking(ws.commit_worktree, run_id, verify_sha, "Seal: restore locked files")
        await blocking(ws.restore, run_id, sealed, excl)
    out = {"sha": sealed, "changed": sealed != verify_sha}
    await blocking(cont.storage.events.append, run_id, "Seal", "seal", out, step_key())
    return out


@DBOS.step()
async def amend_lock(run_id: str, impl_sha: str, old_lock_d: dict[str, Any],
                     new_lock_d: dict[str, Any]) -> dict[str, Any]:
    """Put the repaired locked files on top of the implementation, as a commit; returns it and the repair's diff."""
    cont = c()
    ws = cont.workspace
    excl = cont.config.sandbox.clean_exclude
    old, new = lock_from(old_lock_d), lock_from(new_lock_d)
    assert old is not None and new is not None
    await blocking(ws.restore, run_id, impl_sha, excl)
    files_now = await blocking(ws.files_at, run_id, impl_sha)
    files_lock = await blocking(ws.files_at, run_id, new.lock_sha)
    await blocking(ws.overlay, run_id, new.lock_sha, new.paths, absent_overlay_paths(new, files_now, files_lock))
    sha = await blocking(ws.commit_worktree, run_id, impl_sha, "RepairTests: amended locked tests")
    await blocking(ws.restore, run_id, sha, excl)
    diff = await blocking(ws.diff, run_id, old.lock_sha, new.lock_sha)
    out = {"sha": sha, "diff": diff}
    await blocking(cont.storage.events.append, run_id, "RepairTests", "amend_lock", {"sha": sha}, step_key())
    return out


@DBOS.step()
async def rebaseline(run_id: str, base_sha: str, lock_d: dict[str, Any]) -> dict[str, Any]:
    """CheckRed step 1 only, at a new base (lock rebase, Section 9.11)."""
    cont = c()
    ws = cont.workspace
    lock = lock_from(lock_d)
    assert lock is not None
    run = jsonable(await blocking(cont.storage.runs.get, run_id))
    excl = cont.config.sandbox.clean_exclude
    verify_text = await blocking(_read_text, run_id, lock.lock_sha, VERIFY_TOML)
    cfg = parse_verify_toml(verify_text)
    mapping = parse_acceptance(await blocking(_read_text, run_id, lock.lock_sha, acceptance_path(lock.key)))
    acc_ids = sorted({t for ts in mapping.values() for t in ts})
    results = await baseline_results(run, base_sha, verify_text, cfg)
    await blocking(ws.restore, run_id, lock.lock_sha, excl)
    return make_baseline(results, acc_ids, lock.acceptance).model_dump()
