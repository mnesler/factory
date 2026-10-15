"""The ModelFactory port (spec Section 10)."""

from __future__ import annotations

from typing import Any, Protocol

ROLES = ("codergen", "tier1", "tier2", "review", "triage")


class ModelFactory(Protocol):
    name: str

    def model_for(self, role: str) -> Any:
        """Return a PydanticAI model for a role."""

    def model_name(self, role: str, overrides: dict[str, str] | None = None) -> str: ...

    def override_model(self, slug: str) -> Any:
        """A model for a per-run `--model ROLE=SLUG` override."""
