"""ModelFactory adapters: `openrouter` (default) and `scripted` (tests) (spec Section 10)."""

from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel

from factory.config import ModelsCfg
from factory.ports.models import CODERGEN_STAGES, resolve_slug

ScriptFn = Callable[[str, list[ModelMessage], AgentInfo], ModelResponse]


class OpenRouterModelFactory:
    name = "openrouter"

    def __init__(self, cfg: ModelsCfg):
        self.cfg = cfg
        self._provider: Any = None
        self._models: dict[str, Any] = {}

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
        if role not in self._models:
            self._models[role] = self._model(self.cfg.slug(role))
        return self._models[role]

    def override_model(self, slug: str) -> Any:
        key = f"override:{slug}"
        if key not in self._models:
            self._models[key] = self._model(slug)
        return self._models[key]

    def _model(self, slug: str) -> Any:
        from pydantic_ai.models.openrouter import OpenRouterModel, OpenRouterModelSettings

        routing = self.cfg.routing_for(slug)
        settings = OpenRouterModelSettings(openrouter_provider=routing) if routing else None  # type: ignore[typeddict-item]
        return OpenRouterModel(slug, provider=self._get_provider(), settings=settings)

    def model_name(self, role: str, overrides: dict[str, str] | None = None) -> str:
        return resolve_slug(role, overrides, {r: self.cfg.slug(r) for r in (role, "codergen")})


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

    def model_name(self, role: str, overrides: dict[str, str] | None = None) -> str:
        configured = {"codergen": "scripted-codergen"}
        if role not in CODERGEN_STAGES:
            configured[role] = f"scripted-{role}"
        return resolve_slug(role, overrides, configured)
