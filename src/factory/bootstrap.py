"""The composition root (spec Section 3.4). The only module that imports adapters."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from factory.config import Config
from factory.container import Container

AdapterFactory = Callable[[Config], Any]
REGISTRY: dict[tuple[str, str], AdapterFactory] = {}


def adapter(port: str, name: str) -> Callable[[AdapterFactory], AdapterFactory]:
    def deco(fn: AdapterFactory) -> AdapterFactory:
        REGISTRY[(port, name)] = fn
        return fn

    return deco


# ---- Storage
@adapter("storage", "sqlite")
def _sqlite(cfg: Config) -> Any:
    from factory.adapters.sql.storage import SqliteStorage

    return SqliteStorage(cfg.home)


@adapter("storage", "postgres")
def _postgres(cfg: Config) -> Any:
    from factory.adapters.sql.storage import PostgresStorage

    if not cfg.storage.url:
        raise ValueError("[storage] url is required for the postgres backend")
    return PostgresStorage(cfg.storage.url, cfg.home)


# ---- EventBus, Workspace
@adapter("events", "in_process")
def _bus(cfg: Config) -> Any:
    from factory.adapters.eventbus import InProcessEventBus

    return InProcessEventBus()


@adapter("workspace", "git")
def _git(cfg: Config) -> Any:
    from factory.adapters.workspace_git import GitWorkspace

    return GitWorkspace(cfg.home)


# ---- Sandbox
@adapter("sandbox", "container")
def _container_sandbox(cfg: Config) -> Any:
    from factory.adapters.sandbox_container import ContainerSandbox

    return ContainerSandbox(cfg.sandbox.runtime, cfg.sandbox.proxy_image)


@adapter("sandbox", "none")
def _none_sandbox(cfg: Config) -> Any:
    from factory.adapters.sandbox_none import NoneSandbox

    return NoneSandbox(tuple(cfg.sandbox.env_passthrough))


# ---- Models
@adapter("models", "openrouter")
def _openrouter(cfg: Config) -> Any:
    from factory.adapters.models import OpenRouterModelFactory

    return OpenRouterModelFactory(cfg.models)


@adapter("models", "scripted")
def _scripted(cfg: Config) -> Any:
    from factory.adapters.models import ScriptedModelFactory

    if not cfg.models.script:
        raise ValueError("[models] script = 'module:function' is required for the scripted backend")
    return ScriptedModelFactory(cfg.models.script)


# ---- Forge, CI, Observability
@adapter("forge", "gitea")
def _gitea(cfg: Config) -> Any:
    from factory.adapters.forge_gitea import GiteaForge

    return GiteaForge(cfg.forge.url, cfg.forge.draft_prefix, cfg.forge.bot_user)


@adapter("forge", "fake")
def _fake_forge(cfg: Config) -> Any:
    from factory.adapters.forge_fake import FakeForge

    return FakeForge.persistent(cfg.home / "fake-forge")


@adapter("ci", "drone")
def _drone(cfg: Config) -> Any:
    from factory.adapters.ci_drone import DroneCI
    from factory.adapters.sonar import SonarQube

    return DroneCI(cfg.ci.url, sonar=SonarQube(cfg.ci.sonar_url) if cfg.ci.sonar_url else None)


@adapter("ci", "fake")
def _fake_ci(cfg: Config) -> Any:
    from factory.adapters.ci_fake import FakeCI

    return FakeCI.persistent(cfg.home / "fake-ci.json")


@adapter("observability", "gcp")
def _gcp(cfg: Config) -> Any:
    from factory.adapters.obs_gcp import GcpObservability

    return GcpObservability(cfg.observability.subscription, cfg.environments)


@adapter("observability", "docker")
def _docker_obs(cfg: Config) -> Any:
    from factory.adapters.obs_docker import DockerObservability

    return DockerObservability(cfg.home / "docker-events.json")


@adapter("observability", "fake")
def _fake_obs(cfg: Config) -> Any:
    from factory.adapters.obs_fake import FakeObservability

    return FakeObservability.persistent(cfg.home / "fake-observability.json")


def build(port: str, name: str, cfg: Config) -> Any:
    try:
        factory = REGISTRY[(port, name)]
    except KeyError:
        raise ValueError(f"no {port} adapter named {name!r}") from None
    return factory(cfg)


def build_notifier(cfg: Config, forge_handler: Callable[..., None] | None = None) -> Any:
    from factory.adapters.notifiers import (
        CompositeNotifier,
        DesktopNotifier,
        GiteaNotifier,
        RecordingNotifier,
        WebhookNotifier,
    )

    if cfg.notify.backend == "recording":
        parts: list[Any] = [RecordingNotifier(cfg.home / "notifications.jsonl")]
    else:
        parts = []
        if cfg.notify.desktop:
            parts.append(DesktopNotifier())
    if cfg.notify.webhook:
        parts.append(WebhookNotifier(cfg.notify.webhook))
    if cfg.forge_mode and forge_handler is not None:
        parts.append(GiteaNotifier(forge_handler))
    return CompositeNotifier(parts)


def repo_copier(cfg: Config, log: Callable[[str], None]) -> Any:
    """A RepoCopier for `factory forge copy-repo`, with admin credentials from the environment or the logins file."""
    import os

    from factory.adapters.repo_copy import RepoCopier, stack_password

    logins = cfg.home / "stack-logins.txt"
    gitea = os.environ.get("FACTORY_GITEA_ADMIN_PASSWORD") or stack_password(logins, "Gitea")
    sonar = os.environ.get("FACTORY_SONAR_ADMIN_PASSWORD") or stack_password(logins, "SonarQube")
    if not gitea:
        raise ValueError(f"no Gitea admin password: set FACTORY_GITEA_ADMIN_PASSWORD or add it to {logins}")
    return RepoCopier(cfg.forge.url, cfg.ci.url, cfg.ci.sonar_url, gitea_password=gitea, sonar_password=sonar,
                      drone_token=os.environ.get("FACTORY_DRONE_TOKEN", ""), bot_user=cfg.forge.bot_user,
                      webhook_secret=os.environ.get("FACTORY_GITEA_WEBHOOK_SECRET", ""), log=log)


def build_coders(cfg: Config, sandboxes: dict[str, Any]) -> dict[str, Any]:
    """The off-the-shelf coding agents a run can select (`[coder] engine`, `--coder`); our own loop needs none."""
    from factory.adapters.coder_opencode import OpenCodeCoder

    if "container" not in sandboxes:
        return {}
    return {"opencode": OpenCodeCoder(sandboxes["container"], cfg.coder.opencode_bin)}


def build_container(cfg: Config, **overrides: Any) -> Container:
    """Instantiate the selected adapters. Keyword overrides replace a port's adapter (tests)."""
    from factory.engine.forge_projection import forge_escalation_handler

    def pick(port: str, name: str) -> Any:
        return overrides[port] if port in overrides else build(port, name, cfg)

    sandboxes = overrides.get("sandboxes") or {
        "none": build("sandbox", "none", cfg),
        "container": build("sandbox", "container", cfg),
    }
    return Container(
        config=cfg,
        storage=pick("storage", cfg.storage.backend),
        events=pick("events", "in_process"),
        workspace=pick("workspace", "git"),
        models=pick("models", cfg.models.backend),
        notifier=overrides.get("notifier") or build_notifier(cfg, forge_escalation_handler),
        sandboxes=sandboxes,
        coders=overrides.get("coders") or build_coders(cfg, sandboxes),
        forge=overrides.get("forge") or (build("forge", cfg.forge.backend, cfg) if cfg.forge.backend else None),
        ci=overrides.get("ci") or (build("ci", cfg.ci.backend, cfg) if cfg.ci.backend else None),
        observability=overrides.get("observability") or (
            build("observability", cfg.observability.backend, cfg) if cfg.observability.backend else None),
        extras=overrides.get("extras", {}),
    )
