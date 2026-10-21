"""ModelFactory adapters: `openrouter` (default) and `scripted` (tests) (spec Section 10)."""

from __future__ import annotations

import importlib
import json
import logging
import os
import time
from collections.abc import Callable
from typing import Any

import httpx
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from factory.config import ModelsCfg, base_slug
from factory.ports.models import CODERGEN_STAGES, resolve_slug

ScriptFn = Callable[[str, list[ModelMessage], AgentInfo], ModelResponse]
log = logging.getLogger(__name__)
LIMITS_TTL, LIMITS_RETRY = 3600.0, 300.0  # seconds to keep fetched limits, and to wait after a failed fetch


class OpenRouterModelFactory:
    name = "openrouter"

    def __init__(self, cfg: ModelsCfg, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        self._provider: Any = None
        self._models: dict[str, Any] = {}
        self._transport = transport  # tests
        self._limits: dict[str, tuple[float, dict[str, dict[str, int | None]] | None]] = {}

    def _get_provider(self) -> Any:
        if self._provider is None:
            from openai import AsyncOpenAI
            from pydantic_ai.providers.openrouter import OpenRouterProvider

            # Retries belong to the DBOS model-request step, not the HTTP client.
            client = AsyncOpenAI(base_url="https://openrouter.ai/api/v1",
                                 api_key=os.environ.get("OPENROUTER_API_KEY", "missing-openrouter-api-key"),
                                 max_retries=0, timeout=600)
            self._provider = OpenRouterProvider(openai_client=client)
        return self._provider

    def model_for(self, role: str) -> Any:
        return self.override_model(self.cfg.slug(role))

    def override_model(self, slug: str) -> Any:
        # Keyed by what is sent, so a new default suite or blocked host applies to the next request.
        routing = self.cfg.routing_for(slug)
        key = f"{slug} {json.dumps(routing, sort_keys=True)}"
        if key not in self._models:
            from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings

            settings: dict[str, Any] = {"openrouter_provider": routing} if routing else {}
            if ttl := self.cfg.prompt_cache:
                # Anthropic and Gemini cache only what is marked; hosts that cache on their own ignore the marks.
                settings.update(openrouter_cache_instructions=ttl, openrouter_cache_tool_definitions=ttl,
                                openrouter_cache_messages=ttl)
            self._models[key] = OpenRouterModel(slug, provider=self._get_provider(),
                                                settings=OpenRouterModelSettings(**settings) if settings else None)
        return self._models[key]

    def model_name(self, role: str, overrides: dict[str, str] | None = None) -> str:
        return resolve_slug(role, overrides, {r: self.cfg.slug(r) for r in (role, "codergen")})

    async def limits(self, slug: str) -> dict[str, dict[str, int | None]] | None:
        # OpenRouter lists an endpoint per host and variant (fp8, fast, region); each host keeps its largest limits.
        base = base_slug(slug)
        expires, hosts = self._limits.get(base, (0.0, None))
        if time.monotonic() < expires:
            return hosts
        try:
            async with httpx.AsyncClient(transport=self._transport, timeout=10) as client:
                resp = await client.get(f"https://openrouter.ai/api/v1/models/{base}/endpoints")
                resp.raise_for_status()
            hosts = {}
            for e in resp.json()["data"]["endpoints"]:
                h = hosts.setdefault(e["provider_name"], {"context": None, "max_output": None})
                for key, field in (("context", "context_length"), ("max_output", "max_completion_tokens")):
                    h[key] = max(filter(None, (h[key], e.get(field))), default=None)
            self._limits[base] = (time.monotonic() + LIMITS_TTL, hosts)
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
            log.warning("could not fetch token limits for %s from OpenRouter: %s", base, e)
            hosts = None
            self._limits[base] = (time.monotonic() + LIMITS_RETRY, None)
        return hosts


def load_script(spec: str) -> ScriptFn:
    module, _, attr = spec.partition(":")
    fn = getattr(importlib.import_module(module), attr)
    return fn


class ScriptedModelFactory:
    """FunctionModel per role, driven by `script(role, messages, info)`."""

    name = "scripted"

    def __init__(self, script: ScriptFn | str):
        self.script: ScriptFn = load_script(script) if isinstance(script, str) else script
        self._models: dict[str, FunctionModel] = {}

    def model_for(self, role: str) -> FunctionModel:
        if role not in self._models:
            def fn(messages: list[ModelMessage], info: AgentInfo, _role: str = role) -> ModelResponse:
                return self.script(_role, messages, info)

            self._models[role] = FunctionModel(fn, model_name=f"scripted-{role}")
        return self._models[role]

    def override_model(self, slug: str) -> FunctionModel:
        return self.model_for("codergen")

    async def limits(self, slug: str) -> dict[str, dict[str, int | None]] | None:
        return None

    def model_name(self, role: str, overrides: dict[str, str] | None = None) -> str:
        configured = {"codergen": "scripted-codergen"}
        if role not in CODERGEN_STAGES:
            configured[role] = f"scripted-{role}"
        return resolve_slug(role, overrides, configured)
