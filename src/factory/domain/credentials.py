"""SaaS credentials: the app's manifest and the Drone secret names it maps to.

An app repo declares the environment variables it needs from outside services in `.factory/secrets.toml`.
The manifest holds names only, so an agent may add to it; values are entered by a human in the UI and go
straight to Drone secrets on the deploy repo. Factory never stores or shows a value.

    [CLERK_SECRET_KEY]
    description = "Clerk backend key"
    envs = ["dev", "staging", "prod"]   # default: all three
    optional = false                    # a missing required value fails the deploy
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field

MANIFEST_PATH = ".factory/secrets.toml"
ENVS = ("dev", "staging", "prod")
_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,127}")
# Infra variables the pipelines use themselves; an app variable may not shadow them.
RESERVED = {"PATH", "HOME", "IMAGE", "GIT_SHA", "SERVICE", "GOOGLE_CREDENTIALS", "GITEA_TOKEN", "GITEA_URL"}


class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class SecretSpec:
    name: str
    description: str = ""
    envs: tuple[str, ...] = ENVS
    optional: bool = False


@dataclass(frozen=True)
class PipelineSecret:
    """A secret a pipeline uses itself (Section 15.4): set once per repo, not per environment."""

    name: str
    repo: str  # "app" or "deploy"
    description: str
    pull_request: bool = False  # only the Sonar token may reach pull_request builds
    optional: bool = False


PIPELINE_SECRETS = (
    PipelineSecret("sonar_token", "app", "SonarQube analysis token", pull_request=True),
    PipelineSecret("registry_username", "app", "Container registry user for the image push"),
    PipelineSecret("registry_password", "app", "Container registry password for the image push"),
    PipelineSecret("deploy_bot_token", "app", "Gitea token that commits new digests to the deploy repo"),
    PipelineSecret("deploy_bot_token", "deploy", "Gitea token that opens promotion PRs"),
    PipelineSecret("gcp_deploy_credentials", "deploy", "GCP service account key JSON (Cloud Run targets only)",
                   optional=True),
)


@dataclass
class Manifest:
    secrets: list[SecretSpec] = field(default_factory=list)

    def get(self, name: str) -> SecretSpec | None:
        return next((s for s in self.secrets if s.name == name), None)


def parse_manifest(text: str | None) -> Manifest:
    if not text:
        return Manifest()
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ManifestError(f"{MANIFEST_PATH} is not valid TOML: {e}") from e
    specs = []
    for name, body in data.items():
        if not isinstance(body, dict):
            raise ManifestError(f"{name}: expected a table, e.g. [{name}]")
        if not _NAME.fullmatch(name) or name in RESERVED:
            raise ManifestError(f"{name}: names are UPPER_SNAKE_CASE environment variables and not one of "
                                f"{', '.join(sorted(RESERVED))}")
        envs = tuple(body.get("envs", ENVS))
        unknown = [e for e in envs if e not in ENVS]
        if unknown:
            raise ManifestError(f"{name}: unknown environments {unknown}; use {list(ENVS)}")
        specs.append(SecretSpec(name, str(body.get("description", "")), envs, bool(body.get("optional", False))))
    return Manifest(specs)


def drone_name(env: str, name: str) -> str:
    """The deploy repo's Drone secret holding `name` for `env`."""
    return f"env__{env}__{name}"


def step_var(env: str, name: str) -> str:
    """The variable the deploy step sees; scripts/app_env.py strips the prefix for the target environment."""
    return f"FS__{env}__{name}"


def fingerprint(value: str) -> str:
    """Enough to tell two keys apart without revealing either."""
    return f"…{value[-4:]}" if len(value) >= 16 else ""
