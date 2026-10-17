"""Error normalization golden-file suite (spec Section 11.3)."""

import json
from pathlib import Path

import pytest

from factory.domain.normalize import normalize_args, normalize_error, normalize_text

GOLDEN = json.loads((Path(__file__).parent.parent / "golden" / "normalize.json").read_text())


@pytest.mark.parametrize("case", GOLDEN, ids=[c["name"] for c in GOLDEN])
def test_golden(case):
    assert normalize_error(case["input"]) == case["expected"]


def test_same_error_different_details_share_a_fingerprint():
    a = normalize_error("/work/src/app.py:12:5: error: undefined name 'foo' at 0x7ffe12")
    b = normalize_error("/work/src/app.py:99:1: error: undefined name 'foo' at 0x1234")
    assert a == b


def test_normalize_text_placeholders():
    s = normalize_text("2026-10-14T10:00:00Z took 123 ms in /tmp/pytest-of-u/x id 3f2b6c1e-1111-2222-3333-444455556666")
    assert "<ts>" in s and "<n>" in s and "<tmp>" in s and "<uuid>" in s


def test_args_normalization_is_order_independent():
    assert normalize_args({"b": 1, "a": "/work/x.py"}) == normalize_args({"a": "x.py", "b": 1})
