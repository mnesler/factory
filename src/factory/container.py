"""The process-wide container (spec Section 3.4).

Workflows and steps get ports from here, never through their (serialized) arguments. Bootstrap installs it
before `DBOS.launch()`; calling `container()` earlier raises. This is the one sanctioned global.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from factory.config import Config
from factory.ports.ci import CI
from factory.ports.coder import Coder
from factory.ports.eventbus import EventBus
from factory.ports.forge import Forge
from factory.ports.models import ModelFactory
from factory.ports.notifier import Notifier
from factory.ports.observability import Observability
from factory.ports.sandbox import Sandbox
from factory.ports.storage import Storage
from factory.ports.workspace import Workspace


@dataclass(frozen=True)
class Container:
    config: Config
    storage: Storage
    events: EventBus
    workspace: Workspace
    models: ModelFactory
    notifier: Notifier
    sandboxes: dict[str, Sandbox]
    forge: Forge | None = None
    ci: CI | None = None
    observability: Observability | None = None
    coders: dict[str, Coder] = field(default_factory=dict)
    extras: dict[str, Any] = field(default_factory=dict)

    def sandbox(self, name: str | None = None) -> Sandbox:
        return self.sandboxes[name or self.config.sandbox.backend]


_container: Container | None = None


class ContainerNotInstalled(RuntimeError):
    pass


def install(c: Container | None) -> None:
    global _container
    _container = c


def container() -> Container:
    if _container is None:
        raise ContainerNotInstalled("the container is not installed; bootstrap must run before DBOS.launch()")
    return _container
