"""Onboarding templates must be valid for the tools that read them."""

import re

import pytest
import yaml

from factory.engine.templates import COVERAGE, IMAGES, drone_yml, signed_pipeline, sonar_properties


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
