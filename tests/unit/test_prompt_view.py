"""The effective prompt per overlay target."""

from factory.domain.postmortem import OVERLAY_TARGETS
from factory.domain.prompt_view import effective_prompts
from factory.domain.prompts import BASE_INSTRUCTIONS


def _by_target(overlays):
    return {p["target"]: p for p in effective_prompts(overlays)}


def test_one_entry_per_overlay_target_without_overlays():
    out = _by_target([])
    assert tuple(out) == OVERLAY_TARGETS
    assert out["base"]["effective"] == BASE_INSTRUCTIONS
    assert out["base"]["overlays"] == [] and out["base"]["overlay_chars"] == 0


def test_active_overlays_append_to_their_target_only():
    out = _by_target([
        {"id": 1, "target": "implement", "text": " run the linter first ", "status": "active"},
        {"id": 2, "target": "implement", "text": "ignored", "status": "disabled"},
    ])
    assert out["implement"]["overlays"] == [{"id": 1, "text": "run the linter first"}]
    assert out["implement"]["effective"].endswith("## Local guidance\n- run the linter first")
    assert out["plan"]["overlays"] == []
    assert out["implement"]["chars"] > out["implement"]["base"].__len__()


def test_author_acceptance_shows_a_placeholder_acceptance_path():
    text = _by_target([])["author_acceptance"]["effective"]
    assert "{acceptance_file}" not in text and ".factory/acceptance/<run>.toml" in text
