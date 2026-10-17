"""Onboarding templates must be valid for the tools that read them."""

import re
import tomllib

import pytest
import yaml

from factory.engine.templates import (
    COVERAGE,
    GITIGNORE,
    IMAGES,
    VERIFY,
    drone_yml,
    gitignore_with,
    signed_pipeline,
    sonar_properties,
)


@pytest.mark.parametrize("lang", sorted(IMAGES))
def test_drone_yml_parses_and_tags_images_by_commit(lang):
    docs = list(yaml.safe_load_all(drone_yml("acme/api", lang)))
    assert {d["name"] for d in docs} >= {"pull_request", "push"}
    image = next(s for d in docs for s in d["steps"] if s["name"] == "image")
    assert image["settings"]["tags"] == ["${DRONE_COMMIT_SHA}"]


def test_sonar_scanner_works_outside_the_root_owned_checkout():
    # The scanner image runs as a non-root user and cannot create .scannerwork in Drone's /drone/src.
    assert "sonar.working.directory=/tmp/" in sonar_properties("acme/api")


@pytest.mark.parametrize("lang", sorted(IMAGES))
def test_no_step_is_named_after_a_host_the_pipeline_calls(lang):
    # Drone aliases each step container by its step name, so a step called `sonarqube` makes
    # http://sonarqube:9000 resolve to itself instead of the SonarQube server.
    text = drone_yml("acme/api", lang)
    hosts = set(re.findall(r"https?://([A-Za-z0-9_.-]+)", text))
    names = {s["name"] for d in yaml.safe_load_all(text) for s in d["steps"]}
    assert hosts and not names & hosts


@pytest.mark.parametrize("lang", sorted(IMAGES))
def test_coverage_is_reported_to_sonar(lang):
    # Without a coverage report SonarQube reads new code as 0% covered and its default gate fails every change.
    props = sonar_properties("acme/api", lang)
    report = COVERAGE[lang].split("=", 1)[1].strip()
    assert COVERAGE[lang] in props
    if lang != "node":  # npm test decides its own coverage output
        test = next(s for d in yaml.safe_load_all(drone_yml("acme/api", lang)) for s in d["steps"] if s["name"] == "test")
        assert any(report in c for c in test["commands"])


@pytest.mark.parametrize("lang", sorted(IMAGES))
def test_pipelines_run_one_at_a_time(lang):
    docs = list(yaml.safe_load_all(drone_yml("acme/api", lang)))
    assert all(d["concurrency"] == {"limit": 1} for d in docs)


def test_signed_pipeline_matches_drone_sign_save_layout():
    out = signed_pipeline("kind: pipeline\nname: x\n", "abc123")
    assert out == "kind: pipeline\nname: x\n---\nkind: signature\nhmac: abc123\n\n...\n"
    assert signed_pipeline("kind: pipeline", "h").startswith("kind: pipeline\n---\n")
    assert [d["kind"] for d in yaml.safe_load_all(out) if d] == ["pipeline", "signature"]


def test_python_checks_run_in_the_projects_own_venv():
    # Factory's Python has none of the project's dependencies, so every check must use the repo's .venv.
    cmds = tomllib.loads(VERIFY["python"])["commands"]
    assert cmds[0]["name"] == "deps" and cmds[0]["kind"] == "build"
    assert "requirements.txt" in cmds[0]["run"] and "pyproject.toml" in cmds[0]["run"]
    assert all(c["run"].startswith(".venv/bin/") for c in cmds[1:])


def test_gitignore_keeps_existing_lines_and_adds_only_missing_ones():
    assert gitignore_with(None, "python").startswith("# Added by `factory onboard`\n.venv/\n")
    merged = gitignore_with("*.log\nbuild/\n", "python")
    assert merged.startswith("*.log\nbuild/\n\n# Added by")
    assert merged.count("build/") == 1 and ".venv/" in merged
    complete = "\n".join(GITIGNORE["go"]) + "\n"
    assert gitignore_with(complete, "go") is None


def test_a_failed_quality_gate_explains_itself():
    # The scanner only prints "FAILED"; the report step tells the agent which conditions, issues and hotspots.
    from factory.domain.gate import PIPELINE_FILES
    from factory.engine.templates import SONAR_REPORT, onboarding_files

    for lang in sorted(IMAGES):
        scans = [s for d in yaml.safe_load_all(drone_yml("acme/api", lang)) for s in d["steps"] if s["name"] == "sonar-scan"]
        assert all("|| { python3 .factory/sonar-report.py; exit 1; }" in s["commands"][0] for s in scans)
    files = onboarding_files("acme/api", True, True, False, False)
    assert files[".factory/sonar-report.py"] == SONAR_REPORT and "def main()" in SONAR_REPORT
    compile(SONAR_REPORT, "sonar-report.py", "exec")
    assert ".factory/sonar-report.py" in PIPELINE_FILES  # locked like the pipeline itself
