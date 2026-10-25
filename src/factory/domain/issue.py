"""Issues as specs (spec Section 13.1) and the Plan criteria check (Section 9.3)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel


class Criterion(BaseModel):
    id: str
    text: str
    source: str = "human"  # human | derived


class PlanOutput(BaseModel):
    tasks: list[str]
    criteria: list[Criterion]
    build: str


@dataclass
class IssueSpec:
    title: str
    goal: str
    context: str
    criteria: list[Criterion]
    out_of_scope: str
    base: str | None
    labels: list[str] = field(default_factory=list)


_HEADING = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
_CRITERION = re.compile(r"^\s*[-*]\s*(?:\[[ xX]\]\s*)?([A-Za-z]+\d+)\s*[:.)-]\s*(.+?)\s*$")


def sections(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    matches = list(_HEADING.finditer(body or ""))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        out[m.group(1).strip().lower()] = body[m.end():end].strip()
    return out


def parse_criteria(text: str) -> list[Criterion]:
    crits = []
    for line in text.splitlines():
        m = _CRITERION.match(line)
        if m:
            crits.append(Criterion(id=m.group(1).upper(), text=m.group(2), source="human"))
    return crits


def parse_issue(title: str, body: str, labels: list[str] | None = None) -> IssueSpec | None:
    """None when the issue has no parseable Acceptance criteria section."""
    secs = sections(body or "")
    crit_text = secs.get("acceptance criteria")
    if crit_text is None:
        return None
    criteria = parse_criteria(crit_text)
    if not criteria:
        return None
    base = None
    m = re.search(r"^\s*Base:\s*(\S+)\s*$", body or "", re.MULTILINE)
    if m:
        base = m.group(1)
    return IssueSpec(
        title=title, goal=secs.get("goal", ""), context=secs.get("context", ""), criteria=criteria,
        out_of_scope=secs.get("out of scope", ""), base=base, labels=list(labels or []),
    )


def missing_spec_reason(body: str) -> str:
    secs = sections(body or "")
    if "acceptance criteria" not in secs:
        return "The issue has no `## Acceptance criteria` section."
    return "The `## Acceptance criteria` section has no criteria in the form `- [ ] AC1: <observable behavior>`."


def _ws(text: str) -> str:
    return " ".join(text.split())


def criteria_differences(plan: PlanOutput, human: list[Criterion]) -> list[str]:
    """Every human criterion must appear with the same ID and identical text after whitespace normalization."""
    by_id = {c.id: c for c in plan.criteria}
    diffs = []
    for h in human:
        got = by_id.get(h.id)
        if got is None:
            diffs.append(f"{h.id} is missing; it must appear verbatim: {h.text!r}")
        elif _ws(got.text) != _ws(h.text):
            diffs.append(f"{h.id} was reworded to {got.text!r}; it must read exactly {h.text!r}")
        elif got.source != "human":
            diffs.append(f"{h.id} must have source 'human'")
    return diffs


def with_issue_criteria(planned: list[Criterion], human: list[Criterion]) -> list[Criterion]:
    """The issue's criteria as written, then the plan's own: a planned criterion that reuses a human ID is dropped
    (it is the model's copy), and any other is derived whatever source it claims."""
    ids = {h.id for h in human}
    derived = [cr.model_copy(update={"source": "derived"}) for cr in planned if cr.id not in ids]
    return [h.model_copy(update={"source": "human"}) for h in human] + derived
