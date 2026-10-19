"""The ModelFactory port (spec Section 10)."""

from __future__ import annotations

from typing import Any, Protocol

ROLES = ("codergen", "tier1", "tier2", "review", "triage")
# Codergen nodes by role. Each may have its own model; unset, a stage falls back to `codergen`.
CODERGEN_STAGES = ("plan", "author_acceptance", "implement")
# Every key a run's `models` override may use, in pipeline order.
STAGES = (*CODERGEN_STAGES, "codergen", "review", "tier1", "tier2")


def resolve_slug(role: str, overrides: dict[str, str] | None, configured: dict[str, str]) -> str:
    """The model for a role: run override for the role, then for `codergen` (codergen stages only), then config.

    `configured` maps roles to configured slugs; an empty or missing codergen stage falls back to `codergen`.
    """
    o = overrides or {}
    if role in CODERGEN_STAGES:
        return o.get(role) or o.get("codergen") or configured.get(role) or configured["codergen"]
    return o.get(role) or configured[role]


class ModelFactory(Protocol):
    name: str

    def model_for(self, role: str) -> Any:
        """Return a PydanticAI model for a role."""

    def model_name(self, role: str, overrides: dict[str, str] | None = None) -> str: ...

    def override_model(self, slug: str) -> Any:
        """A model for a per-run `--model ROLE=SLUG` override."""

    async def limits(self, slug: str) -> dict[str, dict[str, int | None]] | None:
        """Token limits per host serving `slug`: {host: {"context": tokens, "max_output": tokens}}; None if unknown."""
