"""Forge mode refuses the `none` sandbox (issue #69, CLAUDE.md)."""

import pytest
from pydantic import ValidationError

from factory.config import ALLOW_NONE_IN_FORGE_ENV, Config, load_config


@pytest.fixture(autouse=True)
def production_rules(monkeypatch):
    monkeypatch.delenv(ALLOW_NONE_IN_FORGE_ENV, raising=False)  # tests/conftest.py sets it for the forge suites


def test_forge_with_none_sandbox_fails_validation():
    with pytest.raises(ValidationError, match="refused when"):
        Config(forge={"backend": "gitea"}, sandbox={"backend": "none"})


def test_load_config_refuses_it_too(tmp_path):
    with pytest.raises(ValidationError, match="refused when"):
        load_config(tmp_path, {"forge": {"backend": "fake"}, "sandbox": {"backend": "none"}})


def test_allowed_without_forge_or_with_container():
    Config(sandbox={"backend": "none"})
    Config(forge={"backend": "gitea"}, sandbox={"backend": "container"})
    Config(forge={"backend": "gitea"})  # the default backend is container


def test_test_override_lifts_it(monkeypatch):
    monkeypatch.setenv(ALLOW_NONE_IN_FORGE_ENV, "1")
    Config(forge={"backend": "gitea"}, sandbox={"backend": "none"})
