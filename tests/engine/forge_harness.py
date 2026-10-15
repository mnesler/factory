"""Forge-mode harness: the engine with the fake forge and fake CI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory.adapters.ci_fake import FakeCI
from factory.adapters.forge_fake import FakeForge
from tests.engine.harness import Engine

REPO = "acme/api"
ISSUE_BODY = """## Goal
Add an `add` function.

## Context
Small utility.

## Acceptance criteria
- [ ] AC1: add returns the sum of two integers

## Out of scope
Nothing else.
"""
PY_FILES = {"README.md": "# api\n", ".gitignore": "build/\n__pycache__/\n.pytest_cache/\n"}


def forge_engine(home: Path, script: Any, config: dict[str, Any] | None = None, files: dict[str, str] | None = None,
                 protect: bool = True) -> Engine:
    forge = FakeForge(home / "fake-forge")
    ci = FakeCI(home / "fake-ci.json")
    if not forge.state_path.exists():
        forge.create_repo(REPO, files or PY_FILES)
        if protect:
            forge.protect_branch(REPO, "main", [], 0)
    cfg = {"forge": {"backend": "fake", "repos": [REPO], "reconcile_interval": "1s"}, "ci": {"backend": "fake"},
           **(config or {})}
    e = Engine(home, script, cfg, forge=forge, ci=ci)
    e.forge, e.ci = forge, ci
    return e
