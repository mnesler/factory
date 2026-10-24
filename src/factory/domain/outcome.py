"""Node outcomes (spec Section 7.3)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class StageStatus(StrEnum):
    SUCCESS = "SUCCESS"
    PARTIAL_SUCCESS = "PARTIAL_SUCCESS"
    RETRY = "RETRY"
    FAIL = "FAIL"
    SKIPPED = "SKIPPED"

    @property
    def succeeded(self) -> bool:
        return self in (StageStatus.SUCCESS, StageStatus.PARTIAL_SUCCESS)


class Outcome(BaseModel):
    """What every node returns. A codergen agent's final structured output is one of these."""

    status: StageStatus
    preferred_label: str | None = None
    suggested_next_ids: list[str] = Field(default_factory=list)
    context_updates: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""
    failure_reason: str | None = None
    # Implement only: locked tests that cannot pass because the test itself is wrong, test ID -> why. Factory checks
    # that each really fails, has it repaired, and keeps the implementation.
    defective_tests: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def success(cls, notes: str = "", **updates: Any) -> Outcome:
        return cls(status=StageStatus.SUCCESS, notes=notes, context_updates=updates)

    @classmethod
    def fail(cls, reason: str, **updates: Any) -> Outcome:
        return cls(status=StageStatus.FAIL, failure_reason=reason, notes=reason, context_updates=updates)
