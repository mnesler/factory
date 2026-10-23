"""Per-stage model selection: run overrides, then `codergen`, then config (spec Section 10)."""

import json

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
    assert set(cfg.suites) == {"claude", "open-weight", "mixed", "budget", "mine"}
    assert cfg.slug("plan") == "x/coder" and cfg.slug("tier2") == "anthropic/claude-sonnet-5.5"
    with pytest.raises(ValueError, match="unknown model suite 'nope'"):
        ModelsCfg(suite="nope")


def test_blocked_hosts_become_openrouter_ignore():
    cfg = ModelsCfg.model_validate({"routing": {"x/coder": {"order": ["Acme"], "ignore": ["Slow"]}},
                                    "blocked_providers": ["z-ai/glm-5.2@CoreWeave", "x/coder@Bad", "Everywhere"]})
    assert cfg.routing_for("z-ai/glm-5.2-20260616") == {"ignore": ["CoreWeave", "Everywhere"]}  # dated slug matches
    assert cfg.routing_for("x/coder") == {"order": ["Acme"], "ignore": ["Slow", "Bad", "Everywhere"]}
    assert cfg.routing_for("a/other") == {"ignore": ["Everywhere"]}
    assert ModelsCfg(blocked_providers=[]).routing_for("z-ai/glm-5.2") is None
    assert ModelsCfg().routing_for("z-ai/glm-5.2") == {"ignore": ["CoreWeave"]}  # the default


def test_the_factory_follows_live_config_changes():
    cfg = ModelsCfg()
    f = OpenRouterModelFactory(cfg)
    assert f.model_for("codergen").model_name == "anthropic/claude-opus-5.5"
    cfg.suite = "open-weight"  # what the Settings page does
    assert f.model_for("codergen").model_name == "z-ai/glm-5.2-20260616"
    assert f.model_for("codergen").settings["openrouter_provider"] == {"ignore": ["CoreWeave"]}
    cfg.blocked_providers = []  # what the Providers page does
    assert "openrouter_provider" not in f.model_for("codergen").settings
    cfg.prompt_cache = ""
    assert OpenRouterModelFactory(cfg).model_for("codergen").settings is None


async def test_routing_reaches_the_openrouter_request():
    import httpx
    from openai import AsyncOpenAI
    from pydantic_ai import Agent
    from pydantic_ai.providers.openrouter import OpenRouterProvider

    sent = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "gen-1", "object": "chat.completion", "created": 0, "model": "z-ai/glm-5.2", "provider": "Inceptron",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})

    f = OpenRouterModelFactory(ModelsCfg(suite="open-weight"))
    f._provider = OpenRouterProvider(openai_client=AsyncOpenAI(
        base_url="https://openrouter.test/api/v1", api_key="k",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply))))
    await Agent(f.model_for("codergen")).run("hi")
    assert sent[0]["provider"] == {"ignore": ["CoreWeave"]}


async def test_prompt_cache_marks_reach_the_openrouter_request():
    import httpx
    from openai import AsyncOpenAI
    from pydantic_ai import Agent
    from pydantic_ai.providers.openrouter import OpenRouterProvider

    sent = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={
            "id": "gen-1", "object": "chat.completion", "created": 0, "model": "anthropic/claude-opus-5.5", "provider": "Anthropic",
            "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})

    f = OpenRouterModelFactory(ModelsCfg(codergen="anthropic/claude-opus-5.5"))
    f._provider = OpenRouterProvider(openai_client=AsyncOpenAI(
        base_url="https://openrouter.test/api/v1", api_key="k",
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply))))
    await Agent(f.model_for("codergen"), instructions="You write code.").run("hi")
    marked = [m for m in sent[0]["messages"] if isinstance(m["content"], list)
              and any("cache_control" in part for part in m["content"])]
    assert {m["role"] for m in marked} == {"system", "user"}, sent[0]["messages"]


async def test_token_limits_come_from_openrouter_per_host_and_are_cached():
    import httpx

    calls = []

    def reply(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if "missing" in request.url.path:
            return httpx.Response(404)
        return httpx.Response(200, json={"data": {"id": "z-ai/glm-5.2", "endpoints": [
            {"provider_name": "Wafer", "context_length": 1048576, "max_completion_tokens": 943718},
            {"provider_name": "Alibaba", "context_length": 1000000, "max_completion_tokens": 131072},
            {"provider_name": "Alibaba", "context_length": 1000000, "max_completion_tokens": None},
            {"provider_name": "Cloudflare", "context_length": 262144, "max_completion_tokens": 235929}]}})

    f = OpenRouterModelFactory(ModelsCfg(), transport=httpx.MockTransport(reply))
    hosts = await f.limits("z-ai/glm-5.2-20260616")
    assert hosts == {"Wafer": {"context": 1048576, "max_output": 943718},
                     "Alibaba": {"context": 1000000, "max_output": 131072},
                     "Cloudflare": {"context": 262144, "max_output": 235929}}
    assert await f.limits("z-ai/glm-5.2") == hosts
    assert calls == ["/api/v1/models/z-ai/glm-5.2/endpoints"]  # date pin dropped, second call cached
    assert await f.limits("x/missing") is None


def test_pinned_hosts_become_openrouter_only_and_caps_resolve_per_model():
    cfg = ModelsCfg(pinned_providers=["z-ai/glm-5.2@Inceptron", "z-ai/glm-5.2@DigitalOcean", "other/m@X"],
                    max_output_by_model={"z-ai/glm-5.2": 8000})
    assert cfg.routing_for("z-ai/glm-5.2-20260616") == {"ignore": ["CoreWeave"], "only": ["Inceptron", "DigitalOcean"]}
    assert cfg.routing_for("deepseek/deepseek-v4.1-flash") is None
    assert cfg.max_output_for("z-ai/glm-5.2-20260616") == 8000
    assert cfg.max_output_for("anthropic/claude-opus-5.5") == 32768


def test_a_response_at_the_cap_is_cut_off_whatever_the_host_says():
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.usage import RequestUsage

    from factory.engine.codergen import is_cut_off

    def resp(reason, out):
        return ModelResponse(parts=[TextPart("x")], finish_reason=reason, usage=RequestUsage(output_tokens=out))

    assert is_cut_off(resp("length", 10), 32768)
    assert is_cut_off(resp("tool_call", 131072), 131072)  # Wafer
    assert not is_cut_off(resp("tool_call", 19692), 32768)
    assert not is_cut_off(resp("tool_call", 131072), None)


def test_retry_after_is_read_from_the_error_body():
    from pydantic_ai.exceptions import ModelHTTPError

    from factory.engine.codergen import retry_after

    def err(body):
        return ModelHTTPError(status_code=429, model_name="m", body=body)

    assert retry_after(err({"metadata": {"headers": {"Retry-After": "10"}}})) == 10.0
    assert retry_after(err({"metadata": {"headers": {"retry-after": "2.5"}}})) == 2.5
    assert retry_after(err({"metadata": {"headers": {"Retry-After": "soon"}}})) is None
    assert retry_after(err("slow down")) is None
