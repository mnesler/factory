"""The locked gate's pure logic (spec Section 9)."""

import pytest

from factory.domain.gate import (
    Baseline,
    CommandResult,
    GateError,
    VerifyConfig,
    absent_overlay_paths,
    canonical_test_id,
    classify_check_red,
    compute_lock,
    environment_only,
    evaluate_verify,
    make_baseline,
    parse_acceptance,
    parse_junit,
    parse_junit_skips,
    parse_verify_toml,
    report_status,
)

JUNIT = """<?xml version="1.0"?>
<testsuites><testsuite name="pytest">
  <testcase classname="tests.test_calc" name="test_add"/>
  <testcase classname="tests.test_calc" name="test_neg"><failure message="x"/></testcase>
  <testcase classname="tests.test_calc" name="test_skip"><skipped/></testcase>
  <testcase classname="tests.test_old" name="test_err"><error message="boom"/></testcase>
</testsuite></testsuites>"""


def test_junit_and_canonical_ids():
    r = parse_junit(JUNIT)
    assert r == {"tests.test_calc::test_add": "pass", "tests.test_calc::test_neg": "fail",
                 "tests.test_calc::test_skip": "skip", "tests.test_old::test_err": "fail"}
    assert canonical_test_id("tests/test_calc.py::test_add") == "tests.test_calc::test_add"


def test_verify_toml_and_mapping():
    cfg = parse_verify_toml('tests=["tests/**"]\n[[commands]]\nname="t"\nkind="test"\nrun="pytest"\nreport="r.xml"\n')
    assert cfg.commands[0].report == "r.xml"
    with pytest.raises(GateError):
        parse_verify_toml(None)
    with pytest.raises(GateError):
        parse_verify_toml("tests = [")
    with pytest.raises(GateError):
        parse_verify_toml("tests = []")
    m = parse_acceptance('[criteria]\nAC1 = ["tests/test_calc.py::test_add"]\nAC2 = "tests.test_calc::test_neg"\n')
    assert m == {"AC1": ["tests.test_calc::test_add"], "AC2": ["tests.test_calc::test_neg"]}


def test_lock_parts():
    cfg = VerifyConfig(tests=["tests/**"], test_config=["conftest.py", "**/conftest.py"])
    lock = compute_lock(key="42", base_sha="b", lock_sha="l",
                        base_files=["src/a.py", "tests/test_old.py", "conftest.py", ".factory/verify.toml"],
                        changed_paths=["tests/test_new.py", ".factory/acceptance/42.toml", "tests/test_old.py"],
                        verify_cfg=cfg)
    assert lock.acceptance == [".factory/acceptance/42.toml", "tests/test_new.py", "tests/test_old.py"]
    assert ".factory/verify.toml" in lock.regression and "conftest.py" in lock.regression
    assert ".drone.yml" in lock.regression and "trivy.yaml" in lock.regression
    assert "tests/test_old.py" not in lock.regression  # changed by AuthorAcceptance -> acceptance part
    greenfield = compute_lock(key="r", base_sha="b", lock_sha="l", base_files=[], changed_paths=["t.py"],
                              verify_cfg=cfg)
    assert ".factory/verify.toml" in greenfield.acceptance


def test_new_test_config_files_are_overlaid_as_absent():
    cfg = VerifyConfig(tests=["tests/**"], test_config=["conftest.py", "**/conftest.py"])
    lock = compute_lock(key="k", base_sha="b", lock_sha="l", base_files=[], changed_paths=["tests/test_a.py"],
                        verify_cfg=cfg)
    absent = absent_overlay_paths(lock, ["src/a.py", "tests/conftest.py", "tests/test_a.py", ".drone.yml"],
                                  ["tests/test_a.py"])
    assert absent == [".drone.yml", "tests/conftest.py"]


def res(name, kind, code, report=None, output=""):
    return CommandResult(name, kind, code, output, report)


def test_check_red_classification():
    mapping = {"AC1": ["t::a"], "AC2": ["t::b"]}
    red = classify_check_red(mapping, ["AC1", "AC2"], [res("u", "test", 1, {"t::a": "fail", "t::b": "fail"})], [])
    assert red.result == "red"
    vac = classify_check_red(mapping, ["AC1", "AC2"], [res("u", "test", 1, {"t::a": "pass", "t::b": "fail"})], [])
    assert vac.result == "vacuous" and vac.passing == ["t::a"]
    absent = classify_check_red(mapping, ["AC1", "AC2"], [res("u", "test", 1, {"t::a": "fail"})], [])
    assert absent.result == "invalid" and "t::b is absent" in absent.invalid[0]
    unmapped = classify_check_red({"AC1": ["t::a"]}, ["AC1", "AC2"], [res("u", "test", 1, {"t::a": "fail"})], [])
    assert unmapped.result == "invalid" and "AC2 maps to no test" in unmapped.invalid[0]
    mapping_x = {"AC1": ["tests.test_x::a"], "AC2": ["tests.test_x::b"]}
    compile_fail = classify_check_red(mapping_x, ["AC1", "AC2"],
                                      [res("u", "test", 2, {"tests.test_x": "fail"},
                                           "ImportError while importing tests/test_x.py")],
                                      ["tests/test_x.py"])
    assert compile_fail.result == "red"
    no_report = classify_check_red(mapping_x, ["AC1", "AC2"],
                                   [res("u", "test", 2, None, "tests/test_x.py:3: cannot import")], ["tests/test_x.py"])
    assert no_report.result == "red"
    ran_but_missing = classify_check_red(mapping_x, ["AC1", "AC2"],
                                         [res("u", "test", 1, {"tests.test_x::a": "fail"},
                                              "FAILED tests/test_x.py::a")], ["tests/test_x.py"])
    assert ran_but_missing.result == "invalid"
    other_compile = classify_check_red(mapping, ["AC1", "AC2"], [res("u", "test", 2, {}, "error in src/a.py")],
                                       ["tests/test_x.py"])
    assert other_compile.result == "invalid"


def test_a_command_that_could_not_run_is_an_environment_failure():
    mapping = {"AC1": ["t::a"]}
    baseline = Baseline(commands={"lint": 0, "deps": 0}, tests={})
    passing = res("u", "test", 0, {"t::a": "pass"})
    missing_tool = evaluate_verify([res("lint", "lint", 127, None, "/bin/sh: 1: ruff: not found\n"), passing],
                                   mapping, baseline)
    assert [f["id"] for f in environment_only(missing_tool.failures, missing_tool.failing_ids)] == ["command:lint"]
    read_only = evaluate_verify([res("deps", "build", 1, None, "Error: [Errno 13] Permission denied: '/w/.venv'"),
                                 passing], mapping, baseline)
    assert environment_only(read_only.failures, read_only.failing_ids)
    real_lint = evaluate_verify([res("lint", "lint", 1, None, "calc.py:1:1: F401 unused import"), passing],
                                mapping, baseline)
    assert environment_only(real_lint.failures, real_lint.failing_ids) == []
    also_a_test = evaluate_verify([res("lint", "lint", 127, None, "ruff: not found"),
                                   res("u", "test", 1, {"t::a": "fail"})], mapping, baseline)
    assert environment_only(also_a_test.failures, also_a_test.failing_ids) == []  # the code has work left


def test_verify_evaluation_rules():
    mapping = {"AC1": ["t::a"]}
    baseline = Baseline(commands={"lint": 0}, tests={"r::ok": "pass", "r::skipped": "skip", "r::broken": "fail"})
    good = evaluate_verify([res("lint", "lint", 0), res("u", "test", 0, {"t::a": "pass", "r::ok": "pass",
                                                                         "r::skipped": "skip", "r::broken": "fail"})],
                           mapping, baseline)
    assert good.ok
    skipped_acceptance = evaluate_verify([res("u", "test", 0, {"t::a": "skip", "r::ok": "pass", "r::skipped": "skip",
                                                               "r::broken": "fail"})], mapping, baseline)
    assert not skipped_acceptance.ok and "t::a" in skipped_acceptance.failing_ids
    regressed = evaluate_verify([res("u", "test", 1, {"t::a": "pass", "r::ok": "fail", "r::skipped": "skip"})],
                                mapping, baseline)
    assert regressed.failing_ids == ["r::ok"]  # broken-at-baseline and skipped-at-baseline are not held higher
    missing = evaluate_verify([res("u", "test", 1, {"t::a": "pass", "r::skipped": "skip", "r::broken": "fail"})],
                              mapping, baseline)
    assert missing.failing_ids == ["r::ok"]
    lint = evaluate_verify([res("lint", "lint", 1), res("u", "test", 0, {"t::a": "pass", "r::ok": "pass",
                                                                         "r::skipped": "pass", "r::broken": "pass"})],
                           mapping, baseline)
    assert lint.failing_ids == ["command:lint"]
    tolerated = evaluate_verify([res("lint", "lint", 1), res("u", "test", 0, {"t::a": "pass", "r::ok": "pass"})],
                                mapping, Baseline(tests={"r::ok": "pass"}), tolerated_commands=["lint"])
    assert tolerated.ok


def test_a_skipped_acceptance_test_carries_its_reason():
    """tsp-demo-mixed 18+1: the test skipped for want of Postgres, Implement read "1 skipped" as green twice."""
    xml = """<testsuites><testsuite name="pytest">
      <testcase classname="tests.test_api" name="test_restart">
        <skipped type="pytest.skip" message="DATABASE_URL is not set">tests/test_api.py:9: DATABASE_URL is not set</skipped>
      </testcase>
      <testcase classname="tests.test_api" name="test_param[a]"><skipped message="no redis"/></testcase>
      <testcase classname="tests.test_api" name="test_ok"/>
    </testsuite></testsuites>"""
    assert parse_junit_skips(xml) == {"tests.test_api::test_restart": "DATABASE_URL is not set",
                                      "tests.test_api::test_param[a]": "no redis"}
    report = parse_junit(xml)
    run = CommandResult("u", "test", 0, "", report, parse_junit_skips(xml))
    assert CommandResult.from_dict(run.to_dict()) == run
    mapping = {"AC1": ["tests.test_api::test_restart", "tests.test_api::test_param", "tests.test_api::test_ok"]}
    v = evaluate_verify([run], mapping, Baseline())
    skipped = [f for f in v.failures if f.get("status") == "skip"]
    assert {f["id"]: f["reason"] for f in skipped} == {"tests.test_api::test_restart": "DATABASE_URL is not set",
                                                       "tests.test_api::test_param": "no redis"}
    assert all("counts as failing" in f["note"] for f in skipped)


def test_a_skipped_acceptance_test_is_not_red():
    """tsp-demo-mixed 18+1: CheckRed took a test skipped for want of Postgres as red; Verify could never pass it."""
    run = CommandResult("u", "test", 0, "", {"t::a": "fail", "t::b[x]": "skip"}, {"t::b[x]": "DATABASE_URL is not set"})
    r = classify_check_red({"AC1": ["t::a", "t::b"]}, ["AC1"], [run], [])
    assert r.result == "invalid" and r.skipped == {"t::b": "DATABASE_URL is not set"}
    assert r.invalid == ["test t::b skipped before any implementation (DATABASE_URL is not set)"]


def test_report_less_test_command_is_one_test():
    b = make_baseline([res("smoke", "test", 0)], [])
    assert b.tests == {"smoke": "pass"}
    v = evaluate_verify([res("smoke", "test", 1)], {}, b)
    assert v.failing_ids == ["smoke"]


def test_tests_in_a_file_author_acceptance_rewrote_are_not_regressions():
    """tsp-demo-mixed 22+1: an earlier test that contradicted the goal is changed at the lock, not regressed."""
    run = CommandResult("u", "test", 0, "", {"tests.test_scope::test_old": "pass", "tests.test_api::test_x": "pass"})
    b = make_baseline([run], [], ["tests/test_scope.py", ".factory/acceptance/22.toml"])
    assert b.tests == {"tests.test_api::test_x": "pass"}


def test_a_bare_acceptance_id_covers_its_parametrized_cases():
    # pytest reports `t::a[x]`, `t::a[y]`; the acceptance map names `t::a`.
    report = {"t::a[x]": "pass", "t::a[y]": "fail", "t::ab": "pass", "t::b[1]": "pass", "t::c": "skip"}
    assert report_status(report, "t::a") == "fail"        # worst case wins
    assert report_status(report, "t::b") == "pass"
    assert report_status(report, "t::c") == "skip"        # exact IDs still match directly
    assert report_status(report, "t::a[x]") == "pass"
    assert report_status(report, "t::d") is None
    assert report_status({"t::ab": "pass"}, "t::a") is None  # a prefix of another name is not a case of it

    mapping = {"AC1": ["t::a"], "AC2": ["t::b"]}
    red = classify_check_red(mapping, ["AC1", "AC2"], [res("u", "test", 1, {"t::a[x]": "fail", "t::b[1]": "fail"})], [])
    assert red.result == "red" and not red.invalid
    vacuous = classify_check_red(mapping, ["AC1", "AC2"], [res("u", "test", 1, {"t::a[x]": "pass", "t::b[1]": "fail"})], [])
    assert vacuous.result == "vacuous" and vacuous.passing == ["t::a"]

    baseline = Baseline(commands={}, tests={})
    ok = evaluate_verify([res("u", "test", 0, {"t::a[x]": "pass", "t::a[y]": "pass", "t::b[1]": "pass"})], mapping, baseline)
    assert ok.ok
    one_bad = evaluate_verify([res("u", "test", 1, {"t::a[x]": "pass", "t::a[y]": "fail", "t::b[1]": "pass"})],
                              mapping, baseline)
    assert not one_bad.ok and one_bad.failing_ids == ["t::a"]


def test_a_command_recorded_by_exit_code_at_baseline_is_not_a_vanished_test_once_it_reports():
    # The baseline repo is empty, so the script skips itself and the command has no report: it is recorded by name.
    baseline = Baseline(commands={}, tests={"backend": "pass"})
    reports_now = res("backend", "test", 0, {"tests.test_a::test_x": "pass"})
    assert evaluate_verify([reports_now], {}, baseline).ok
    failing_now = res("backend", "test", 1, {"tests.test_a::test_x": "fail"})
    assert evaluate_verify([failing_now], {}, baseline).failing_ids == ["backend"]
