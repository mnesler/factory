"""Per-stage model selection: run overrides, then `codergen`, then config (spec Section 10)."""

import pytest

from factory.adapters.models import OpenRouterModelFactory
from factory.config import ModelsCfg
from factory.ports.models import resolve_slug

CONFIGURED = {"codergen": "cfg/codergen", "plan": "", "implement": "cfg/implement", "review": "cfg/review"}


@pytest.mark.parametrize(("role", "overrides", "expected"), [
    ("plan", {}, "cfg/codergen"),                                   # empty stage falls back to codergen
    ("implement", {}, "cfg/implement"),                             # configured stage
    ("implement", {"codergen": "run/all"}, "run/all"),              # run-wide codergen beats stage config
    ("implement", {"codergen": "run/all", "implement": "run/impl"}, "run/impl"),
    ("review", {"codergen": "run/all"}, "cfg/review"),              # codergen never leaks into non-codergen roles
    ("review", {"review": "run/review"}, "run/review"),
])
def test_resolve_slug_precedence(role, overrides, expected):
    assert resolve_slug(role, overrides, CONFIGURED) == expected


def test_openrouter_factory_resolves_stages_from_config():
    f = OpenRouterModelFactory(ModelsCfg(codergen="a/big", plan="a/small"))
    assert f.model_name("plan") == "a/small"
    assert f.model_name("author_acceptance") == "a/big"
    assert f.model_name("plan", {"plan": "x/y"}) == "x/y"
    assert f.model_name("tier1") == ModelsCfg().tier1


def test_a_suite_replaces_the_defaults_but_not_roles_set_in_config():
    cfg = ModelsCfg(suite="open-weight", review="me/reviewer")
    assert cfg.slug("implement") == cfg.suites["open-weight"]["codergen"]  # unset stage falls back to the suite
    assert cfg.slug("tier1") == "z-ai/glm-5.3-flash-20260826"
    assert cfg.slug("review") == "me/reviewer"
    assert ModelsCfg().slug("implement") == "anthropic/claude-opus-5.5"


def test_config_suites_add_to_the_builtin_ones():
    cfg = ModelsCfg.model_validate({"suite": "mine", "suites": {"mine": {"codergen": "x/coder"}}})
    assert set(cfg.suites) == {"claude", "open-weight", "mine"}
    assert cfg.slug("plan") == "x/coder" and cfg.slug("tier2") == "anthropic/claude-sonnet-5.5"
    with pytest.raises(ValueError, match="unknown model suite 'nope'"):
        ModelsCfg(suite="nope")
