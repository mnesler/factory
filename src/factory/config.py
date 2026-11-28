"""Configuration: `$FACTORY_HOME/config.toml` (spec Section 20.2)."""

from __future__ import annotations

import os
import re
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def factory_home() -> Path:
    return Path(os.environ.get("FACTORY_HOME", "~/.factory")).expanduser()


def parse_duration(value: str | int | float) -> float:
    """'60s', '60m', '24h', '1d', or a number of seconds."""
    if isinstance(value, (int, float)):
        return float(value)
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h|d)?\s*", value)
    if not m:
        raise ValueError(f"invalid duration {value!r}")
    n, unit = float(m.group(1)), m.group(2) or "s"
    return n * {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


class StorageCfg(BaseModel):
    backend: str = "sqlite"
    url: str | None = None


class CoderCfg(BaseModel):
    """The agent that runs codergen nodes: Factory's own loop, or an off-the-shelf one inside the sandbox."""

    engine: Literal["factory", "opencode"] = "factory"
    opencode_bin: str = ""  # path to the opencode binary on the host; empty looks it up on PATH and in ~/.opencode/bin
    timeout: str = "60m"  # wall-clock limit for one node
    max_response_tokens: int = 200_000  # a single response past this is a runaway (see CoderRequest)
    # Per-model prices in USD per million tokens (input, output, cache_read, cache_write), by undated slug; these
    # add to DEFAULT_PRICES.
    prices: dict[str, dict[str, float]] = Field(default_factory=dict)

    def price_of(self, slug: str) -> dict[str, float] | None:
        key = _DATE_PIN.sub("", slug)
        return {**DEFAULT_PRICES, **self.prices}.get(key)


class DaemonCfg(BaseModel):
    port: int = 8765
    concurrency: int = 2
    host: str = "127.0.0.1"
    public_url: str = ""  # e.g. http://factory.localhost; defaults to http://127.0.0.1:<port>


class SandboxCfg(BaseModel):
    backend: str = "container"
    image: str = "mcr.microsoft.com/devcontainers/base:ubuntu"
    network: str | list[str] = "off"
    clean_exclude: list[str] = Field(default_factory=lambda: ["node_modules", ".venv", "target"])
    runtime: str = ""  # docker or podman; auto-detected when empty
    proxy_image: str = "ubuntu/squid:latest"
    # Host variables the `none` sandbox passes to tool commands, e.g. TEST_DATABASE_URL. Others are dropped.
    env_passthrough: list[str] = Field(default_factory=list)


# Named model lineups. A run picks one with `suite`; `[models] suite` makes one the default for every run, forge runs
# included. `[models.suites.NAME]` in config.toml adds a suite or replaces a built-in one.
DEFAULT_SUITES: dict[str, dict[str, str]] = {
    # Dated OpenRouter slugs pin a release, so runs stay comparable when a plain slug moves to a newer one.
    "claude": {
        "codergen": "anthropic/claude-opus-5.5-20260921", "review": "anthropic/claude-sonnet-5.5-20260928",
        "tier1": "anthropic/claude-haiku-5.5-20261007", "tier2": "anthropic/claude-sonnet-5.5-20260928",
        "triage": "anthropic/claude-sonnet-5.5-20260928", "postmortem": "anthropic/claude-sonnet-5.5-20260928",
    },
    # Downloadable weights only; z-ai/glm-5.3 is stronger at the same price but its weights are still gated.
    "open-weight": {
        "codergen": "z-ai/glm-5.2-20260616", "review": "deepseek/deepseek-v4.1-flash-20260910",
        "tier1": "z-ai/glm-5.3-flash-20260826", "tier2": "deepseek/deepseek-v4.1-flash-20260910",
        "triage": "deepseek/deepseek-v4.1-flash-20260910", "postmortem": "deepseek/deepseek-v4.1-flash-20260910",
    },
    # Sonnet writes and reviews the code, where judgement matters; Haiku and DeepSeek take the cheap calls. In the
    # October open-weight round GLM 5.2 kept reporting work done that review rejected, and DeepSeek Flash approved code
    # it had rejected eight times, so neither writes or reviews here.
    "mixed": {
        "codergen": "anthropic/claude-sonnet-5.5-20260928", "review": "anthropic/claude-sonnet-5.5-20260928",
        "tier1": "anthropic/claude-haiku-5.5-20261007", "tier2": "deepseek/deepseek-v4.1-flash-20260910",
        "triage": "anthropic/claude-haiku-5.5-20261007", "postmortem": "deepseek/deepseek-v4.1-flash-20260910",
    },
    # As "mixed" with Haiku writing the code ($0.10/$0.50 per million tokens against Sonnet's $2/$10).
    "budget": {
        "codergen": "anthropic/claude-haiku-5.5-20261007", "review": "anthropic/claude-sonnet-5.5-20260928",
        "tier1": "anthropic/claude-haiku-5.5-20261007", "tier2": "deepseek/deepseek-v4.1-flash-20260910",
        "triage": "anthropic/claude-haiku-5.5-20261007", "postmortem": "deepseek/deepseek-v4.1-flash-20260910",
    },
}

# USD per million tokens, by undated model slug: input, output, cache_read, cache_write. Used to price OpenCode runs,
# whose agent computes cost itself and has no price for Factory's dated slugs. The Anthropic cache rates are 0.1x
# (read) and 1.25x (write) of input. A model missing here is priced at 0; `[coder.prices]` adds or replaces one.
DEFAULT_PRICES: dict[str, dict[str, float]] = {
    "anthropic/claude-sonnet-5.5": {"input": 2.0, "output": 10.0, "cache_read": 0.2, "cache_write": 2.5},
    "anthropic/claude-haiku-5.5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
}

# Hosts OpenRouter must not use: "Provider" for every model, "model@Provider" for one (slug without its date pin).
# In the October tsp-demo runs CoreWeave sent 7 of 136 GLM 5.2 responses to the 131,072-token output ceiling, cutting
# off the tool call; the other hosts sent none in 127.
DEFAULT_BLOCKED_PROVIDERS = ["z-ai/glm-5.2@CoreWeave"]
# Output tokens a model may write in one response. In 1,000+ recorded responses the longest real one was 19.7K; every
# longer one was the model stuck repeating itself until the host's cap (65K or 131K) stopped it.
DEFAULT_MAX_OUTPUT = 32768
_DATE_PIN = re.compile(r"-\d{8}$")


class ModelsCfg(BaseModel):
    backend: str = "openrouter"
    suite: str = ""  # a key of `suites`; its models replace the defaults below, but roles set in config still win
    suites: dict[str, dict[str, str]] = Field(default_factory=lambda: {k: dict(v) for k, v in DEFAULT_SUITES.items()})
    script: str = ""  # scripted backend: "module:function"
    codergen: str = "anthropic/claude-opus-5.5"
    # Per-stage codergen models (Plan, AuthorAcceptance, Implement); empty uses `codergen`.
    plan: str = ""
    author_acceptance: str = ""
    implement: str = ""
    tier1: str = "anthropic/claude-haiku-5.5"
    tier2: str = "anthropic/claude-sonnet-5.5"
    review: str = "anthropic/claude-sonnet-5.5"
    triage: str = "anthropic/claude-sonnet-5.5"
    postmortem: str = "anthropic/claude-sonnet-5.5"
    # A rate-limited or overloaded reply (429, 502, 503, 529) is waited out inside the request, honouring Retry-After,
    # starting at `retry_interval_seconds` and doubling to a minute, for up to `rate_limit_wait` before the step's own
    # retries see it. OpenRouter's admission control can refuse requests for minutes at a time.
    retry_interval_seconds: float = 2.0
    rate_limit_wait: str = "3m"
    # OpenRouter host routing per model, keyed by slug without its date pin: OpenRouter's `provider` object (order,
    # only, allow_fallbacks, ...: https://openrouter.ai/docs/features/provider-routing).
    routing: dict[str, dict[str, Any]] = Field(default_factory=dict)
    blocked_providers: list[str] = Field(default_factory=lambda: list(DEFAULT_BLOCKED_PROVIDERS))
    # "model@Provider": once a model has pins, only its pinned hosts serve it (OpenRouter's `only`).
    pinned_providers: list[str] = Field(default_factory=list)
    # A response cut off at the cap is retried once at the cap, then once with the host's own cap (see RoleModel).
    max_output: int = DEFAULT_MAX_OUTPUT
    max_output_by_model: dict[str, int] = Field(default_factory=dict)  # keyed like `routing`
    # OpenRouter prompt caching: cache_control marks on instructions, tools and the latest message, so each turn of an
    # agent loop re-reads the conversation so far from cache. "5m" or "1h" (Anthropic's TTLs); "" sends no marks.
    prompt_cache: Literal["", "5m", "1h"] = "5m"

    @field_validator("suites")
    @classmethod
    def _keep_builtin_suites(cls, v: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
        return {**{k: dict(m) for k, m in DEFAULT_SUITES.items()}, **v}

    @model_validator(mode="after")
    def _known_suite(self) -> ModelsCfg:
        if self.suite and self.suite not in self.suites:
            raise ValueError(f"unknown model suite {self.suite!r}; choose from {', '.join(self.suites)}")
        return self

    def slug(self, role: str) -> str:
        set_here = getattr(self, role) if role in self.model_fields_set else ""
        chosen = set_here or self.suites.get(self.suite, {}).get(role) or getattr(self, role)
        return chosen or (self.slug("codergen") if role != "codergen" else "")

    def max_output_for(self, slug: str) -> int:
        return self.max_output_by_model.get(slug) or self.max_output_by_model.get(base_slug(slug)) or self.max_output

    def routing_for(self, slug: str) -> dict[str, Any] | None:
        """OpenRouter's `provider` object for a model: its `routing` entry (matched on the slug, then on the slug
        without its date pin) with the blocked hosts added to `ignore` and the pinned ones to `only`. None when there
        is nothing to send."""
        base = base_slug(slug)
        routing = dict(self.routing.get(slug) or self.routing.get(base) or {})
        blocked = [b.split("@", 1)[-1] for b in self.blocked_providers if "@" not in b or b.split("@", 1)[0] == base]
        ignore = list(dict.fromkeys([*routing.get("ignore", []), *blocked]))
        if ignore:
            routing["ignore"] = ignore
        if pinned := self.pinned_for(base):
            routing["only"] = list(dict.fromkeys([*routing.get("only", []), *pinned]))
        return routing or None

    def pinned_for(self, slug: str) -> list[str]:
        base = base_slug(slug)
        return [p.split("@", 1)[1] for p in self.pinned_providers if p.split("@", 1)[0] == base]


def base_slug(slug: str) -> str:
    """A model slug without its date pin: `z-ai/glm-5.2-20260616` -> `z-ai/glm-5.2`."""
    return _DATE_PIN.sub("", slug)


class JudgesCfg(BaseModel):
    enabled: bool = True
    threshold_tier1: float = 0.85
    threshold_tier2: float = 0.70


class WatchdogCfg(BaseModel):
    loop_repeats: int = 3
    error_cascade: dict[str, int] = Field(default_factory=lambda: {"count": 3, "of_last": 10})
    stagnation_rounds: int = 20
    no_progress_verifies: int = 3
    cooldown_rounds: int = 10


class CalibrationCfg(BaseModel):
    min_verdicts: int = 20
    target_precision: float = 0.8
    observation_rounds: int = 15
    observation_node_runs: int = 3


class RoundsCfg(BaseModel):
    simple: int = 3
    default: int = 5
    complex: int = 8


class GateCfg(BaseModel):
    # What happens when Implement reports a locked test as defective and Verify confirms it fails: "auto" has the
    # test repaired by a short session on just that test, keeps the implementation, and tells you; "off" leaves the
    # test locked, as before.
    test_repair: Literal["auto", "off"] = "auto"
    # A floor for how long a verify.toml test command may run. The file's own `timeout_ms` defaults to 10 minutes and
    # is locked for a run; a suite that grows past it (tsp-demo-mixed 37+1, with solver and frontend tests) would
    # leave no report, so every acceptance test counted as failing.
    command_timeout: str = "30m"


class NotifyCfg(BaseModel):
    backend: str = ""  # "recording" for tests; otherwise composite of the flags below
    desktop: bool = True
    webhook: str = ""


class ReposCfg(BaseModel):
    roots: list[str] = Field(default_factory=lambda: ["~"])
    depth: int = 2
    new_repo_dir: str = "~"


class ForgeCfg(BaseModel):
    backend: str = ""  # "gitea" or "fake"; empty = standalone only
    url: str = "http://gitea.localhost"
    repos: list[str] = Field(default_factory=list)
    reconcile_interval: str = "60s"
    draft_prefix: str = "WIP:"
    bot_user: str = "factory-bot"
    webhook_url: str = ""  # where Gitea should POST; default <public_url>/api/forge/gitea/webhook


class CICfg(BaseModel):
    backend: str = ""  # "drone" or "fake"
    url: str = "http://drone.localhost"
    timeout: str = "60m"
    required_context: str = "continuous-integration/drone/pr"
    sonar_url: str = ""  # SonarQube, to explain failed quality gates; token in FACTORY_SONAR_TOKEN


class DeliveryCfg(BaseModel):
    merge: str = "auto"
    merge_style: str = "squash"


class ReleaseCfg(BaseModel):
    staging: str = "auto"
    apps: dict[str, str] = Field(default_factory=dict)  # app repo -> deploy repo


class EnvironmentCfg(BaseModel):
    target: str = "cloudrun"
    project: str = ""
    region: str = ""


class ObservabilityCfg(BaseModel):
    backend: str = ""  # "gcp", "docker" or "fake"
    subscription: str = ""
    poll_interval: str = "60s"


class IncidentsCfg(BaseModel):
    auto_queue: list[str] = Field(default_factory=list)
    max_new_per_hour: int = 5
    resolve_after: str = "24h"


class PostmortemCfg(BaseModel):
    enabled: bool = True
    sweep_interval: str = "60s"
    lookback: str = "24h"
    triggers: list[str] = Field(default_factory=lambda: ["failed", "stopped", "costly", "escaped_defect"])
    costly_verifies: int = 3
    costly_tokens: int = 2_000_000


class TelemetryCfg(BaseModel):
    """OpenTelemetry export over OTLP/HTTP (Section 4.1). Headers come from OTEL_EXPORTER_OTLP_HEADERS."""

    enabled: bool = False
    endpoint: str = "http://localhost:4318"
    service_name: str = "factory"
    traces: bool = True
    metrics: bool = True
    logs: bool = True
    include_content: bool = True  # prompts, completions and tool arguments on model spans
    # Phoenix project for scheduled background work (the reconciler ticks every minute), so it doesn't bury the runs
    # in the default project. "" keeps every span in one project.
    background_project: str = "factory-background"
    metric_interval: str = "30s"


class UiCfg(BaseModel):
    # Link template for "open in editor": {path} is the absolute path in the run's workspace, {line} the line
    # (":{line}" is dropped when there is none). Empty picks VS Code: vscode://vscode-remote/wsl+<distro>{path}:{line}
    # under WSL, vscode://file{path}:{line} elsewhere.
    editor_url: str = ""


# Test suites run forge flows on the host sandbox; setting this lifts the refusal. Never set it outside tests.
ALLOW_NONE_IN_FORGE_ENV = "FACTORY_TEST_ALLOW_NONE_SANDBOX_IN_FORGE"


def forge_sandbox_error(cfg: Config) -> str | None:
    """Forge runs execute untrusted issue text; the `none` sandbox would run it on the host (spec 6.4)."""
    if cfg.forge_mode and cfg.sandbox.backend == "none" and not os.environ.get(ALLOW_NONE_IN_FORGE_ENV):
        return ("[sandbox] backend = \"none\" runs agent tools directly on this machine and is refused when "
                "[forge] is configured; use the container backend")
    return None


class Config(BaseModel):
    home: Path = Field(default_factory=factory_home)
    storage: StorageCfg = Field(default_factory=StorageCfg)
    daemon: DaemonCfg = Field(default_factory=DaemonCfg)
    sandbox: SandboxCfg = Field(default_factory=SandboxCfg)
    coder: CoderCfg = Field(default_factory=CoderCfg)
    models: ModelsCfg = Field(default_factory=ModelsCfg)
    judges: JudgesCfg = Field(default_factory=JudgesCfg)
    watchdog: WatchdogCfg = Field(default_factory=WatchdogCfg)
    calibration: CalibrationCfg = Field(default_factory=CalibrationCfg)
    rounds: RoundsCfg = Field(default_factory=RoundsCfg)
    gate: GateCfg = Field(default_factory=GateCfg)
    notify: NotifyCfg = Field(default_factory=NotifyCfg)
    repos: ReposCfg = Field(default_factory=ReposCfg)
    forge: ForgeCfg = Field(default_factory=ForgeCfg)
    ci: CICfg = Field(default_factory=CICfg)
    delivery: DeliveryCfg = Field(default_factory=DeliveryCfg)
    release: ReleaseCfg = Field(default_factory=ReleaseCfg)
    environments: dict[str, EnvironmentCfg] = Field(default_factory=dict)
    observability: ObservabilityCfg = Field(default_factory=ObservabilityCfg)
    incidents: IncidentsCfg = Field(default_factory=IncidentsCfg)
    postmortem: PostmortemCfg = Field(default_factory=PostmortemCfg)
    telemetry: TelemetryCfg = Field(default_factory=TelemetryCfg)
    ui: UiCfg = Field(default_factory=UiCfg)

    @model_validator(mode="after")
    def _forge_needs_isolation(self) -> Config:
        if (reason := forge_sandbox_error(self)):
            raise ValueError(reason)
        return self

    @property
    def forge_mode(self) -> bool:
        return bool(self.forge.backend)

    @property
    def public_url(self) -> str:
        return self.daemon.public_url or f"http://127.0.0.1:{self.daemon.port}"

    def run_url(self, run_id: str) -> str:
        from urllib.parse import quote

        return f"{self.public_url}/runs/?id={quote(run_id, safe='')}"


SETTINGS_FILE = "settings.toml"


def add_forge_repo(repo: str, home: Path | None = None) -> bool:
    """Add `repo` to `[forge] repos` in config.toml, keeping the rest of the file as written. False if it was there."""
    path = (home or factory_home()) / "config.toml"
    text = path.read_text() if path.exists() else ""
    section = re.search(r"(?ms)^\[forge\][^\n]*\n(.*?)(?=^\[|\Z)", text)
    if section is None:
        path.write_text(text + ("\n" if text and not text.endswith("\n") else "") + f'\n[forge]\nrepos = ["{repo}"]\n')
        return True
    line = re.search(r'(?ms)^repos\s*=\s*\[(.*?)\]', section.group(1))
    if line is None:
        at = section.start(1)
        path.write_text(text[:at] + f'repos = ["{repo}"]\n' + text[at:])
        return True
    current = re.findall(r'"([^"]+)"', line.group(1))
    if repo in current:
        return False
    start, end = section.start(1) + line.start(), section.start(1) + line.end()
    path.write_text(text[:start] + "repos = [" + ", ".join(f'"{r}"' for r in [*current, repo]) + "]" + text[end:])
    return True


def load_config(home: Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    home = (home or factory_home()).expanduser()
    data: dict[str, Any] = {}
    path = home / "config.toml"
    if path.exists():
        data = tomllib.loads(path.read_text())
    # Choices made in the web UI (Settings) are kept apart from the hand-edited config.toml, and win over it.
    if (ui := home / SETTINGS_FILE).exists():
        data = deep_merge(data, tomllib.loads(ui.read_text()))
    if overrides:
        data = deep_merge(data, overrides)
    data["home"] = home
    return Config.model_validate(data)


def deep_merge(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out = dict(a)
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out
