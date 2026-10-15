"""The Forge port (spec Section 3.3)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass
class Issue:
    repo: str
    number: int
    title: str
    body: str
    labels: list[str] = field(default_factory=list)
    state: str = "open"
    author: str = ""


@dataclass
class Comment:
    id: int
    repo: str
    number: int
    author: str
    body: str


@dataclass
class PR:
    repo: str
    number: int
    head: str
    base: str
    title: str
    body: str
    state: str  # open | closed
    merged: bool
    mergeable: bool
    head_sha: str
    draft: bool = False
    merge_sha: str | None = None


@dataclass
class Status:
    context: str
    state: str  # pending | success | failure | error
    target_url: str = ""


@dataclass
class Event:
    kind: str           # issues | issue_comment | pull_request | push | status
    repo: str
    delivery_id: str
    payload: dict[str, Any]


@dataclass
class Rejected:
    reason: str


@dataclass
class MergeOutcome:
    result: str  # merged | already_merged | not_mergeable
    sha: str | None = None


class Forge(Protocol):
    name: str

    def verify_webhook(self, headers: dict[str, str], body: bytes) -> Event | Rejected: ...
    def clone_url(self, repo: str) -> str: ...
    def default_branch(self, repo: str) -> str: ...
    def get_issue(self, repo: str, number: int) -> Issue: ...
    def list_issues(self, repo: str, labels: list[str]) -> list[Issue]: ...
    def create_issue(self, repo: str, title: str, body: str, labels: list[str]) -> Issue: ...
    def close_issue(self, repo: str, number: int) -> None: ...
    def set_labels(self, repo: str, number: int, add: list[str], remove: list[str]) -> None: ...
    def upsert_comment(self, repo: str, number: int, key: str, body: str) -> int: ...
    def list_comments(self, repo: str, number: int, since_id: int = 0) -> list[Comment]: ...
    def react(self, repo: str, comment_id: int, reaction: str) -> None: ...
    def push(self, repo: str, branch: str, sha: str, expected_sha: str | None, source: Any) -> str:
        """Force-with-lease. Returns "pushed", "noop" or "rejected". `source` pushes the objects."""
    def branch_sha(self, repo: str, branch: str) -> str | None: ...
    def ensure_pr(self, repo: str, head: str, base: str, title: str, body: str, draft: bool) -> PR: ...
    def update_pr(self, repo: str, pr: int, title: str | None = None, body: str | None = None,
                  draft: bool | None = None) -> PR: ...
    def get_pr(self, repo: str, pr: int) -> PR: ...
    def merge_pr(self, repo: str, pr: int, sha: str, style: str, message: str = "") -> MergeOutcome: ...
    def get_statuses(self, repo: str, sha: str) -> list[Status]: ...
    def user_permission(self, repo: str, user: str) -> str: ...
    def search_marker(self, repo: str, marker: str) -> list[Issue | Comment]: ...
    def ensure_labels(self, repo: str, labels: list[dict[str, Any]]) -> None: ...
    def ensure_webhook(self, repo: str, url: str, secret: str) -> None: ...
    def protect_branch(self, repo: str, branch: str, required_contexts: list[str], approvals: int) -> None: ...
    def get_file(self, repo: str, path: str, ref: str | None = None) -> str | None: ...
    def open_files_pr(self, repo: str, branch: str, title: str, body: str, files: dict[str, str]) -> PR: ...
