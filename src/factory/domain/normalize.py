"""Normalization for error fingerprints, argument hashes and finding hashes (spec Section 11.3).

Pure functions; covered by a golden-file suite.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

_UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
_HEX_ADDR = re.compile(r"\b0x[0-9a-fA-F]+\b")
_LONG_HEX = re.compile(r"\b[0-9a-f]{12,64}\b")
_TIMESTAMP = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
    r"|\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\b"
)
_TEMP = re.compile(r"(?:/tmp|/var/folders|/private/var)/[^\s:'\"]+|\btmp[A-Za-z0-9_]{4,}\b")
_LINE_COL = re.compile(r"(?i)\b(line|ln|col|column)\s*[:=]?\s*\d+")
_FILE_LINE = re.compile(r"(\.[A-Za-z0-9]+):\d+(?::\d+)?")
_NUMBER = re.compile(r"(?<![\w<])[-+]?\d+(?:\.\d+)?(?![\w>])")
_WS = re.compile(r"\s+")
_DIAG = re.compile(r"\b(error|fatal|panic|FAIL|failed|E\d{3,5}|TS\d{3,5})\b[:\[]?|^\S+:\d+(?::\d+)?:\s", re.IGNORECASE)
_EXC = re.compile(r"\b([A-Za-z_][\w.]*(?:Error|Exception|Failure|Warning))\b:\s*(.*)$")


def make_repo_relative(text: str, roots: tuple[str, ...] = ("/work/",)) -> str:
    for root in roots:
        text = text.replace(root, "")
    return text


def normalize_text(text: str, roots: tuple[str, ...] = ("/work/",)) -> str:
    s = make_repo_relative(text, roots)
    s = _UUID.sub("<uuid>", s)
    s = _TIMESTAMP.sub("<ts>", s)
    s = _TEMP.sub("<tmp>", s)
    s = _HEX_ADDR.sub("<addr>", s)
    s = _LONG_HEX.sub("<hex>", s)
    s = _LINE_COL.sub(lambda m: f"{m.group(1).lower()} <n>", s)
    s = _FILE_LINE.sub(r"\1:<n>", s)
    s = _NUMBER.sub("<n>", s)
    s = _WS.sub(" ", s)
    return s.strip()


def normalize_error(text: str, roots: tuple[str, ...] = ("/work/",)) -> str:
    """Keep the exception or diagnostic type and the first message line only."""
    lines = [ln for ln in text.strip().splitlines() if ln.strip()]
    if not lines:
        return ""
    error_type = ""
    message = ""
    for ln in lines:
        m = _EXC.search(ln)
        if m:
            error_type, message = m.group(1), m.group(2)
    if not error_type:
        for ln in lines:
            if _DIAG.search(ln):
                message = ln
                break
        else:
            message = lines[0]
    first = message.strip().splitlines()[0] if message.strip() else ""
    return normalize_text(f"{error_type}: {first}" if error_type else first, roots)


def normalize_args(args: Any, roots: tuple[str, ...] = ("/work/",)) -> str:
    def norm(v: Any) -> Any:
        if isinstance(v, str):
            return _WS.sub(" ", make_repo_relative(v, roots)).strip()
        if isinstance(v, dict):
            return {k: norm(v[k]) for k in sorted(v)}
        if isinstance(v, (list, tuple)):
            return [norm(x) for x in v]
        return v

    return json.dumps(norm(args), sort_keys=True, separators=(",", ":"))


def short_hash(text: str, n: int = 12) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:n]


def normalize_finding(message: str, path: str | None = None, criterion: str | None = None) -> str:
    return "|".join([criterion or "", path or "", normalize_text(message).lower()])
