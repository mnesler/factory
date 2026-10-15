"""Tool output truncation (spec Section 8.2). Characters first, then lines."""

from __future__ import annotations

CHAR_LIMITS: dict[str, tuple[int, str]] = {
    "read_file": (50_000, "head_tail"),
    "shell": (30_000, "head_tail"),
    "grep": (20_000, "tail"),
    "glob": (20_000, "tail"),
    "list_dir": (20_000, "tail"),
    "edit_file": (10_000, "tail"),
    "write_file": (1_000, "tail"),
    # CI and incident logs reuse the shell rules.
    "ci_log": (30_000, "head_tail"),
    "incident_log": (30_000, "head_tail"),
}
LINE_LIMITS: dict[str, int] = {
    "shell": 256, "grep": 200, "glob": 500, "list_dir": 500, "ci_log": 256, "incident_log": 256,
}


def truncate_chars(text: str, limit: int, mode: str) -> str:
    if len(text) <= limit:
        return text
    removed = len(text) - limit
    if mode == "head_tail":
        half = limit // 2
        return (
            text[:half]
            + f"\n\n[WARNING: Tool output was truncated. {removed} characters were removed from the middle. "
            "The full output is available in the event log. If you need to see specific parts, "
            "re-run the tool with more targeted parameters.]\n\n"
            + text[len(text) - (limit - half):]
        )
    return (
        f"[WARNING: Tool output was truncated. First {removed} characters were removed. "
        "The full output is available in the event log.]\n\n"
        + text[len(text) - limit:]
    )


def truncate_lines(text: str, limit: int) -> str:
    lines = text.split("\n")
    if len(lines) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    omitted = len(lines) - limit
    return "\n".join([*lines[:head], f"[... {omitted} lines omitted ...]", *lines[len(lines) - tail:]])


def truncate_output(tool: str, text: str) -> str:
    limit, mode = CHAR_LIMITS.get(tool, (30_000, "head_tail"))
    out = truncate_chars(text, limit, mode)
    if tool in LINE_LIMITS:
        out = truncate_lines(out, LINE_LIMITS[tool])
    return out
