"""The edge condition language (spec Section 7.5).

    ConditionExpr ::= Clause ( '&&' Clause )*
    Clause        ::= Key Operator Literal | Key
    Key           ::= 'outcome' | 'preferred_label' | 'context.' Path
    Operator      ::= '=' | '!='
    Literal       ::= '"' String '"' | BareLiteral
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from factory.domain.outcome import Outcome


class ConditionError(ValueError):
    pass


_IDENT = r"[A-Za-z_][A-Za-z0-9_-]*"
_KEY = re.compile(rf"^(outcome|preferred_label|context\.{_IDENT}(?:\.{_IDENT})*)$")
_BARE = re.compile(r"^[A-Za-z0-9_.:-]+$")


@dataclass(frozen=True)
class Clause:
    key: str
    op: str | None  # '=', '!=', or None for a bare key
    literal: str | None


def parse_condition(expr: str) -> list[Clause]:
    if expr is None or not expr.strip():
        raise ConditionError("empty condition")
    clauses = []
    for raw in _split_and(expr):
        raw = raw.strip()
        if not raw:
            raise ConditionError(f"empty clause in {expr!r}")
        clauses.append(_parse_clause(raw))
    return clauses


def _split_and(expr: str) -> list[str]:
    parts, buf, in_quote, i = [], [], False, 0
    while i < len(expr):
        c = expr[i]
        if c == '"':
            in_quote = not in_quote
        if not in_quote and expr.startswith("&&", i):
            parts.append("".join(buf))
            buf = []
            i += 2
            continue
        buf.append(c)
        i += 1
    if in_quote:
        raise ConditionError(f"unterminated string in {expr!r}")
    parts.append("".join(buf))
    return parts


def _parse_clause(raw: str) -> Clause:
    m = re.match(r"^(.*?)(!=|=)(.*)$", raw)
    if not m:
        key = raw.strip()
        if not _KEY.match(key):
            raise ConditionError(f"invalid key {key!r}")
        return Clause(key, None, None)
    key, op, lit = m.group(1).strip(), m.group(2), m.group(3).strip()
    if not _KEY.match(key):
        raise ConditionError(f"invalid key {key!r}")
    if lit.startswith('"'):
        if len(lit) < 2 or not lit.endswith('"'):
            raise ConditionError(f"invalid string literal {lit!r}")
        lit = lit[1:-1]
        if '"' in lit:
            raise ConditionError(f"invalid string literal {lit!r}")
    elif not _BARE.match(lit):
        raise ConditionError(f"invalid literal {lit!r}")
    return Clause(key, op, lit)


def resolve_key(key: str, outcome: Outcome, ctx: Mapping[str, Any]) -> str:
    if key == "outcome":
        return outcome.status.value.lower()
    if key == "preferred_label":
        return outcome.preferred_label or ""
    path = key[len("context."):]
    value = ctx.get(path)
    return _stringify(value)


def _stringify(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def evaluate_condition(expr: str, outcome: Outcome, ctx: Mapping[str, Any]) -> bool:
    for clause in parse_condition(expr):
        value = resolve_key(clause.key, outcome, ctx)
        if clause.op is None:
            if value in ("", "false", "0"):
                return False
        elif clause.op == "=":
            if value != clause.literal:
                return False
        elif value == clause.literal:
            return False
    return True
