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


# Where a tool's full output goes when it is cut, relative to the work tree. The snapshot repo ignores it.
OUTPUT_DIR = ".factory-out"


def _where(saved_as: str | None) -> str:
    if saved_as:
        return f"The full output is saved at {saved_as}; read the part you need with `sed -n` or `grep`."
    return "The full output is available in the event log."


def truncate_chars(text: str, limit: int, mode: str, saved_as: str | None = None) -> str:
    if len(text) <= limit:
        return text
    removed = len(text) - limit
    if mode == "head_tail":
        half = limit // 2
        return (
            text[:half]
            + f"\n\n[WARNING: Tool output was truncated. {removed} characters were removed from the middle. "
            f"{_where(saved_as)} If you need to see specific parts, "
            "re-run the tool with more targeted parameters.]\n\n"
            + text[len(text) - (limit - half):]
        )
    return (
        f"[WARNING: Tool output was truncated. First {removed} characters were removed. "
        f"{_where(saved_as)}]\n\n"
        + text[len(text) - limit:]
    )


def truncate_lines(text: str, limit: int, saved_as: str | None = None) -> str:
    lines = text.split("\n")
    if len(lines) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    omitted = len(lines) - limit
    note = f"[... {omitted} lines omitted" + (f"; full output at {saved_as}" if saved_as else "") + " ...]"
    return "\n".join([*lines[:head], note, *lines[len(lines) - tail:]])


def is_truncated(tool: str, text: str) -> bool:
    return truncate_output(tool, text) != text


def truncate_output(tool: str, text: str, saved_as: str | None = None) -> str:
    limit, mode = CHAR_LIMITS.get(tool, (30_000, "head_tail"))
    out = truncate_chars(text, limit, mode, saved_as)
    if tool in LINE_LIMITS:
        out = truncate_lines(out, LINE_LIMITS[tool], saved_as)
    return out
