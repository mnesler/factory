"""The effective system prompt of each node: the base text plus the active overlays (spec Sections 8.3, 12.5)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from factory.domain.gate import acceptance_path
from factory.domain.postmortem import OVERLAY_TARGETS, apply_overlays, overlay_section
from factory.domain.prompts import (
    AUTHOR_ACCEPTANCE_PROMPT,
    BASE_INSTRUCTIONS,
    IMPLEMENT_PROMPT,
    PLAN_PROMPT,
    REVIEW_PROMPT,
)

# What an overlay target adds to. `base` is the system prompt of every coding node; the others are the node's task
# prompt. RepairTests shares the author_acceptance target, so those overlays reach it too.
TARGET_TEXT = {
    "base": BASE_INSTRUCTIONS,
    "plan": PLAN_PROMPT,
    "author_acceptance": AUTHOR_ACCEPTANCE_PROMPT.replace("{acceptance_file}", acceptance_path("<run>")),
    "implement": IMPLEMENT_PROMPT,
    "review": REVIEW_PROMPT,
}
assert tuple(TARGET_TEXT) == OVERLAY_TARGETS


def effective_prompts(overlays: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """One entry per overlay target. `overlays` are rows (as `overlay_snapshot` yields) and only active ones count."""
    active = [o for o in overlays if o.get("status", "active") == "active"]
    out = []
    for target, text in TARGET_TEXT.items():
        used = [{"id": o["id"], "text": o["text"].strip()} for o in active
                if o.get("target") == target and o.get("text", "").strip()]
        effective = apply_overlays(text, active, target)
        out.append({
            "target": target, "base": text, "overlays": used, "effective": effective,
            "overlay_chars": len(overlay_section(active, target)), "chars": len(effective),
            # A rough size for budgeting; the real count depends on the model's tokenizer.
            "approx_tokens": len(effective) // 4,
        })
    return out
