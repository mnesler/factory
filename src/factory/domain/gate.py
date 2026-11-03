"""The locked gate: verify.toml, JUnit reports, the locked set, CheckRed and Verify (spec Section 9).

Everything here is pure; the engine runs commands and git, then calls these functions.
"""

from __future__ import annotations

import re
import tomllib
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from factory.domain.globs import matches_any

VERIFY_TOML = ".factory/verify.toml"
# Locked whether or not they exist at the base: pipeline definitions, and the guidance agents are given.
PIPELINE_FILES = (".drone.yml", "trivy.yaml", "sonar-project.properties", ".factory/notes.md")
STATUS_RANK = {"pass": 2, "skip": 1, "fail": 0}


def acceptance_path(key: str) -> str:
    return f".factory/acceptance/{key}.toml"


# ---------------------------------------------------------------- verify.toml


class VerifyCommand(BaseModel):
    name: str
    kind: str = "test"  # build | lint | test
    run: str
    report: str | None = None
    timeout_ms: int = 600_000


class VerifyConfig(BaseModel):
    tests: list[str] = Field(default_factory=lambda: ["tests/**", "test/**", "**/*_test.*", "**/test_*.*"])
    test_config: list[str] = Field(default_factory=list)
    commands: list[VerifyCommand] = Field(default_factory=list)

    @classmethod
    def parse(cls, text: str) -> VerifyConfig:
        data = tomllib.loads(text)
        return cls.model_validate(data)


class GateError(ValueError):
    pass


def parse_verify_toml(text: str | None) -> VerifyConfig:
    if text is None:
        raise GateError(f"{VERIFY_TOML} is missing")
    try:
        cfg = VerifyConfig.parse(text)
    except Exception as exc:
        raise GateError(f"{VERIFY_TOML} does not parse: {exc}") from exc
    if not cfg.commands:
        raise GateError(f"{VERIFY_TOML} declares no commands")
    return cfg


# ---------------------------------------------------------------- test IDs and JUnit


def canonical_test_id(test_id: str) -> str:
    """`tests/test_x.py::test_a` and `tests.test_x::test_a` name the same test."""
    test_id = test_id.strip()
    if "::" in test_id:
        head, _, tail = test_id.partition("::")
        head = re.sub(r"\.py$", "", head).replace("/", ".")
        return f"{head}::{tail}"
    return test_id


def parse_junit(xml_text: str) -> dict[str, str]:
    """Map canonical test ID -> pass | fail | skip. Raises ValueError if unparseable."""
    root = ET.fromstring(xml_text)
    results: dict[str, str] = {}
    for case in root.iter("testcase"):
        name = case.get("name", "")
        classname = case.get("classname", "")
        if not name and not classname:
            continue  # pytest records an interrupted session (a killed run) as a nameless case: not a test
        tid = canonical_test_id(f"{classname}::{name}" if classname else name)
        status = "pass"
        for child in case:
            tag = child.tag.lower()
            if tag in ("failure", "error"):
                status = "fail"
                break
            if tag == "skipped":
                status = "skip"
        prev = results.get(tid)
        results[tid] = status if prev is None else min(prev, status, key=STATUS_RANK.__getitem__)
    return results


def parse_junit_skips(xml_text: str) -> dict[str, str]:
    """Map canonical test ID -> why it was skipped, for skipped tests. Raises ValueError if unparseable."""
    reasons: dict[str, str] = {}
    for case in ET.fromstring(xml_text).iter("testcase"):
        skipped = next((ch for ch in case if ch.tag.lower() == "skipped"), None)
        if skipped is None:
            continue
        name, classname = case.get("name", ""), case.get("classname", "")
        if not name and not classname:
            continue
        tid = canonical_test_id(f"{classname}::{name}" if classname else name)
        reasons[tid] = (skipped.get("message") or skipped.text or "").strip()[:500]
    return reasons


def parse_junit_failures(xml_text: str) -> dict[str, str]:
    """Map canonical test ID -> the failure's message and traceback, for failed tests. Raises ValueError if bad XML."""
    details: dict[str, str] = {}
    for case in ET.fromstring(xml_text).iter("testcase"):
        bad = next((ch for ch in case if ch.tag.lower() in ("failure", "error")), None)
        if bad is None:
            continue
        name, classname = case.get("name", ""), case.get("classname", "")
        if not name and not classname:
            continue
        tid = canonical_test_id(f"{classname}::{name}" if classname else name)
        details.setdefault(tid, f"{bad.get('message') or ''}\n{bad.text or ''}".strip()[-2000:])
    return details


# The location line that ends a pytest traceback names the file the exception was raised in and its type.
_RAISED_IN = re.compile(r"^(?P<file>[\w./\\-]+\.py):\d+: (?P<exc>[A-Za-z]+)\s*$", re.M)
# Errors that, raised in a test's own code, mean the test is written wrong rather than the feature missing.
TEST_CODE_ERRORS = frozenset({"TypeError", "NameError", "UnboundLocalError"})


def error_in_test_code(detail: str, locked_paths: Iterable[str]) -> str | None:
    """The error line when a failure's traceback ends in a locked test file with an error that points at the test
    itself (a call that is wrong whatever the feature does), else None."""
    raised = list(_RAISED_IN.finditer(detail or ""))
    if not raised or raised[-1].group("exc") not in TEST_CODE_ERRORS:
        return None
    if raised[-1].group("file").replace("\\", "/") not in set(locked_paths):
        return None
    errors = [ln[1:].strip() for ln in detail.splitlines() if ln.startswith("E ")]
    return errors[0] if errors else raised[-1].group("exc")


@dataclass
class CommandResult:
    name: str
    kind: str
    exit_code: int
    output: str = ""
    report: dict[str, str] | None = None  # None: no parseable report
    skips: dict[str, str] | None = None  # skipped test ID -> reason, from the same report
    failures: dict[str, str] | None = None  # failed test ID -> message and traceback, from the same report

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "exit_code": self.exit_code,
                "output": self.output, "report": self.report, "skips": self.skips, "failures": self.failures}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> CommandResult:
        return cls(d["name"], d["kind"], d["exit_code"], d.get("output", ""), d.get("report"), d.get("skips"),
                   d.get("failures"))


def collect_tests(results: Iterable[CommandResult]) -> dict[str, str]:
    tests: dict[str, str] = {}
    for r in results:
        if r.kind != "test":
            continue
        if r.report is None:
            tests[canonical_test_id(r.name)] = "pass" if r.exit_code == 0 else "fail"
        else:
            tests.update(r.report)
    return tests


# ---------------------------------------------------------------- acceptance mapping


def parse_acceptance(text: str | None) -> dict[str, list[str]]:
    if text is None:
        raise GateError("acceptance mapping is missing")
    try:
        data = tomllib.loads(text)
    except Exception as exc:
        raise GateError(f"acceptance mapping does not parse: {exc}") from exc
    criteria = data.get("criteria", data)
    out: dict[str, list[str]] = {}
    for cid, tests in criteria.items():
        if isinstance(tests, str):
            tests = [tests]
        if not isinstance(tests, list):
            raise GateError(f"criterion {cid!r} must map to a list of test IDs")
        out[str(cid)] = [canonical_test_id(str(t)) for t in tests]
    return out


def acceptance_ids(mapping: Mapping[str, list[str]]) -> list[str]:
    return sorted({t for tests in mapping.values() for t in tests})


def report_status(tests: Mapping[str, str], test_id: str) -> str | None:
    """A test's status in a report. A parametrized test is reported once per case (`id[case]`); its bare ID stands
    for all of them and takes the worst case's status. None when the report has no such test."""
    if test_id in tests:
        return tests[test_id]
    cases = [status for tid, status in tests.items() if tid.startswith(test_id + "[")]
    return min(cases, key=STATUS_RANK.__getitem__) if cases else None


# ---------------------------------------------------------------- the locked set


class Lock(BaseModel):
    lock_sha: str
    base_sha: str
    key: str
    acceptance: list[str]          # paths
    regression: list[str]          # paths
    test_config: list[str] = Field(default_factory=list)  # globs: new matching files are overlaid as absent
    tests: list[str] = Field(default_factory=list)        # globs

    @property
    def paths(self) -> list[str]:
        return sorted(set(self.acceptance) | set(self.regression))


def compute_lock(
    *,
    key: str,
    base_sha: str,
    lock_sha: str,
    base_files: Iterable[str],
    changed_paths: Iterable[str],
    verify_cfg: VerifyConfig,
) -> Lock:
    base_files = set(base_files)
    acceptance = set(changed_paths)
    acceptance.add(acceptance_path(key))
    if VERIFY_TOML not in base_files:
        acceptance.add(VERIFY_TOML)
    regression = {p for p in base_files if matches_any(p, verify_cfg.tests + verify_cfg.test_config)}
    if VERIFY_TOML in base_files:
        regression.add(VERIFY_TOML)
    regression.update(PIPELINE_FILES)
    regression -= acceptance
    return Lock(
        lock_sha=lock_sha, base_sha=base_sha, key=key,
        acceptance=sorted(acceptance), regression=sorted(regression),
        test_config=list(verify_cfg.test_config), tests=list(verify_cfg.tests),
    )


def absent_overlay_paths(lock: Lock, files_now: Iterable[str], files_at_lock: Iterable[str]) -> list[str]:
    """Paths to delete during the overlay: locked paths absent at lock_sha, and new test-config files."""
    at_lock = set(files_at_lock)
    out = set()
    for p in files_now:
        if p in at_lock:
            continue
        if p in lock.paths or matches_any(p, lock.test_config):
            out.add(p)
    return sorted(out)


# ---------------------------------------------------------------- baseline, CheckRed and Verify


class Baseline(BaseModel):
    commands: dict[str, int] = Field(default_factory=dict)  # build/lint name -> exit code
    tests: dict[str, str] = Field(default_factory=dict)     # regression test ID -> status

    def failing_commands(self) -> list[str]:
        return sorted(n for n, code in self.commands.items() if code != 0)


def make_baseline(results: Iterable[CommandResult], acceptance: Iterable[str],
                  acceptance_paths: Iterable[str] = ()) -> Baseline:
    """Build/lint exit codes and regression test statuses before the change. Tests in files AuthorAcceptance wrote or
    rewrote are left out: an earlier test it changed because it contradicted the goal (tsp-demo-mixed 22+1, an M0
    test forbidding kepler.gl) would otherwise count as a regression once its old version is gone."""
    results = list(results)
    acc = set(acceptance)
    rewritten = {_module_of(canonical_test_id(p + "::x")) for p in acceptance_paths if not p.startswith(".factory/")}
    return Baseline(
        commands={r.name: r.exit_code for r in results if r.kind in ("build", "lint")},
        tests={t: s for t, s in collect_tests(results).items() if t not in acc and _module_of(t) not in rewritten},
    )


@dataclass
class CheckRedResult:
    result: str  # red | vacuous | invalid
    passing: list[str] = field(default_factory=list)
    invalid: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)  # skipped acceptance test ID -> why


def collect_failures(results: Iterable[CommandResult]) -> dict[str, str]:
    return {t: why for r in results if r.failures for t, why in r.failures.items()}


def failure_detail(details: Mapping[str, str], test_id: str) -> str:
    """A bare parametrized ID takes its first failed case's detail."""
    return details.get(test_id) or next((d for t, d in details.items() if t.startswith(test_id + "[")), "")


def collect_skips(results: Iterable[CommandResult]) -> dict[str, str]:
    return {t: why for r in results if r.skips for t, why in r.skips.items()}


def skip_reason(skips: Mapping[str, str], test_id: str) -> str:
    """Why a test skipped; a bare parametrized ID takes its first skipped case's reason."""
    return skips.get(test_id) or next((why for t, why in skips.items() if t.startswith(test_id + "[")), "")


def classify_check_red(
    mapping: Mapping[str, list[str]],
    criteria: Iterable[str],
    results: Iterable[CommandResult],
    acceptance_paths: Iterable[str],
) -> CheckRedResult:
    results = list(results)
    invalid: list[str] = []
    for cid in criteria:
        if not mapping.get(cid):
            invalid.append(f"criterion {cid} maps to no test")
    for cid, tests in mapping.items():
        if not tests and f"criterion {cid} maps to no test" not in invalid:
            invalid.append(f"criterion {cid} maps to no test")
    tests = collect_tests(results)
    ids = acceptance_ids(mapping)
    passing = sorted(t for t in ids if report_status(tests, t) == "pass")
    if passing:
        return CheckRedResult("vacuous", passing=passing, invalid=invalid)
    missing = [t for t in ids if report_status(tests, t) is None]
    if missing:
        invalid.extend(f"test {t} is absent from the report" for t in missing
                       if not _compile_failure(t, results, acceptance_paths))
    # A skip is not red: Verify fails a skipped acceptance test, so one that skips for want of something the sandbox
    # lacks can never pass (tsp-demo-mixed 18+1, no Postgres).
    skips = collect_skips(results)
    skipped = {t: skip_reason(skips, t) or "no reason given" for t in ids if report_status(tests, t) == "skip"}
    invalid.extend(f"test {t} skipped before any implementation ({why})" for t, why in skipped.items())
    if invalid:
        return CheckRedResult("invalid", invalid=invalid, skipped=skipped)
    return CheckRedResult("red")


def _module_of(test_id: str) -> str:
    return test_id.split("::", 1)[0]


def _compile_failure(test_id: str, results: list[CommandResult], acceptance_paths: Iterable[str]) -> bool:
    """A missing acceptance test counts as red only if its file failed to compile: the report has no test cases
    from its module (and records a failure for it), or, without a report, the output names an acceptance file."""
    module = _module_of(test_id)
    paths = [p for p in acceptance_paths if not p.startswith(".factory/")]
    for r in results:
        if r.kind != "test" or r.exit_code == 0:
            continue
        if r.report is not None:
            has_cases = any(k.startswith(module + "::") for k in r.report)
            module_error = any(k == module or (module in k and r.report[k] == "fail" and "::" not in k)
                               for k in r.report)
            if not has_cases and (module_error or any(p in r.output for p in paths
                                                      if canonical_test_id(p + "::x").startswith(module + "::"))):
                return True
        elif any(p in r.output for p in paths):
            return True
    return False


@dataclass
class VerifyResult:
    ok: bool
    failures: list[dict[str, Any]]
    failing_ids: list[str]

    @property
    def failing_count(self) -> int:
        return len(self.failing_ids)


# A command that could not run at all: the shell could not find or execute it, or the OS refused a file. Editing the
# code cannot fix that (tsp-demo-mixed 38+1: `ruff: not found` and a read-only venv sent unchanged code back to
# Implement for five rounds).
ENVIRONMENT_EXIT_CODES = (126, 127)
ENVIRONMENT_OUTPUT = re.compile(r"command not found|: not found\s*$|Permission denied", re.IGNORECASE | re.MULTILINE)


def environment_failure(exit_code: int, output: str) -> bool:
    return exit_code in ENVIRONMENT_EXIT_CODES or bool(ENVIRONMENT_OUTPUT.search(output or ""))


def environment_only(failures: Iterable[Mapping[str, Any]], failing_ids: Iterable[str]) -> list[dict[str, Any]]:
    """The command failures, when every failing check is a command the environment kept from running; else []."""
    env = {f["id"]: dict(f) for f in failures if f.get("environment")}
    ids = list(failing_ids)
    return [env[i] for i in ids] if ids and all(i in env for i in ids) else []


SKIP_NOTE = ("a skipped acceptance test counts as failing: it has to run and pass. Make its skip condition false; "
             "if the environment cannot provide what it needs, report FAIL and say what is missing.")


def evaluate_verify(
    results: Iterable[CommandResult],
    mapping: Mapping[str, list[str]],
    baseline: Baseline,
    tolerated_commands: Iterable[str] = (),
) -> VerifyResult:
    results = list(results)
    tolerated = set(tolerated_commands)
    failures: list[dict[str, Any]] = []
    failing: set[str] = set()
    for r in results:
        if r.kind in ("build", "lint") and r.exit_code != 0 and r.name not in tolerated:
            failures.append({"kind": r.kind, "id": f"command:{r.name}", "output": r.output, "exit_code": r.exit_code,
                             "environment": environment_failure(r.exit_code, r.output)})
            failing.add(f"command:{r.name}")
    tests = collect_tests(results)
    outputs = {r.name: r.output for r in results if r.kind == "test"}
    test_output = "\n".join(outputs.values())
    skips = collect_skips(results)
    details = collect_failures(results)
    for tid in acceptance_ids(mapping):
        status = report_status(tests, tid) or "missing"
        if status != "pass":
            failure: dict[str, Any] = {"kind": "acceptance", "id": tid, "status": status}
            if detail := failure_detail(details, tid):
                failure["detail"] = detail
            if status == "skip":
                failure["reason"] = skip_reason(skips, tid)
                failure["note"] = SKIP_NOTE
            failures.append(failure)
            failing.add(tid)
    # A command with no parseable report is recorded by its exit code under its own name. If it has a report now (its
    # script skipped itself on the empty baseline repo and runs for real after the change), that name is gone from the
    # report, so it follows the command's exit code instead of counting as a vanished test.
    by_command = {canonical_test_id(r.name): "pass" if r.exit_code == 0 else "fail" for r in results
                  if r.kind == "test"}
    for tid, base_status in baseline.tests.items():
        if not tid:
            continue  # a baseline recorded before nameless cases were ignored
        status = tests.get(tid) or by_command.get(tid, "fail")
        if STATUS_RANK[status] < STATUS_RANK[base_status]:
            failures.append({"kind": "regression", "id": tid, "status": status, "baseline": base_status,
                             **({"detail": details[tid]} if tid in details else {})})
            failing.add(tid)
    if failures and test_output:
        failures.append({"kind": "output", "id": "test-output", "output": test_output})
    ok = not failing
    return VerifyResult(ok=ok, failures=failures, failing_ids=sorted(failing))
