"""The CI port (spec Section 15)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol


@dataclass
class Build:
    number: int
    status: str  # pending | running | success | failure | error | killed | blocked
    sha: str
    event: str = "pull_request"
    failed_steps: list[str] = field(default_factory=list)
    errored_before_run: bool = False

    @property
    def final(self) -> bool:
        return self.status in ("success", "failure", "error", "killed")


@dataclass
class RepoSettings:
    protected: bool
    pull_request_secrets: list[str]  # secrets available to pull_request events
    exists: bool = True


class CI(Protocol):
    name: str

    def latest_build(self, repo: str, sha: str, event: str = "pull_request") -> Build | None: ...
    def get_build(self, repo: str, number: int) -> Build | None: ...
    def failed_step_logs(self, repo: str, number: int) -> list[tuple[str, str]]: ...
    def restart(self, repo: str, number: int) -> int: ...
    def repo_settings(self, repo: str) -> RepoSettings: ...
    # Secret values are write-only: the port can name them, never read them back.
    def list_secrets(self, repo: str) -> list[str] | None: ...  # None: the repo is not active in CI
    def set_secret(self, repo: str, name: str, value: str, pull_request: bool = False) -> None: ...
    def delete_secret(self, repo: str, name: str) -> None: ...
