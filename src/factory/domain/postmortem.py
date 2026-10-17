"""Post-mortems, lessons and prompt overlays (spec Sections 12.3-12.5). Pure functions over plain records."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from factory.domain.normalize import normalize_error, normalize_text, short_hash
from factory.domain.watchdog import HUMAN_ONLY

TRIGGERS = ("failed", "stopped", "costly", "escaped_defect", "manual")
RUN_END_TRIGGERS = ("failed", "stopped", "costly")
KINDS = ("memory", "project_note", "factory_change", "environment")
OVERLAY_TARGETS = ("base", "plan", "author_acceptance", "implement", "review")
MEMORY_ACTIONS = ("continue", "steer")
PACK_BUDGET = 120 * 1024
NOTES_FILE = ".factory/notes.md"
NOTES_HEADER = "# Notes for Factory agents\n\nLessons from Factory post-mortems, accepted by a human.\n"


class Lesson(BaseModel):
    kind: Literal["memory", "project_note", "factory_change", "environment"]
    text: str = Field(description="The lesson itself, written to stand alone for a reader who never saw this run")
    evidence: list[int] = Field(default_factory=list, description="run_events ids from the pack (at least one)")
    same_as: int | None = Field(default=None, description="The id of an open lesson from the pack this repeats")
    signature: str | None = Field(default=None, description="memory only: a signature that tripped in this run")
    action: Literal["continue", "steer"] | None = Field(default=None, description="memory only")
    target: Literal["base", "plan", "author_acceptance", "implement", "review"] | None = Field(
        default=None, description="factory_change only: the prompt the guidance is appended to")


class PostMortem(BaseModel):
    outcome_quality: Literal["clean", "costly", "failed", "escaped_defect"]
    root_cause: Literal["agent_behavior", "factory_prompt", "spec_ambiguity", "repo_setup", "environment",
                        "provider", "flaky", "human_decision"]
    first_bad_event: int | None = Field(default=None, description="A run_events id from the pack")
    narrative: str
    lessons: list[Lesson] = Field(default_factory=list)


# ---------------------------------------------------------------- triggers


@dataclass
class RunStats:
    human_pauses: int = 0
    tier2_verdicts: int = 0
    verify_runs: int = 0
    tokens: int = 0
    signatures: set[str] = field(default_factory=set)


def run_stats(run: Mapping[str, Any], events: Iterable[Mapping[str, Any]]) -> RunStats:
    s = RunStats()
    pauses: set[str] = set()
    for e in events:
        p = e.get("payload") or {}
        kind = e["kind"]
        if kind == "runs" and (p.get("pause") or {}).get("kind") == "human":
            pauses.add(p["pause"].get("pause_id") or str(e["id"]))
        elif kind == "judge_verdicts" and p.get("tier") == 2:
            s.tier2_verdicts += 1
        elif kind == "verify":
            s.verify_runs += 1
        elif kind == "watchdog_events" and p.get("signature"):
            s.signatures.add(p["signature"])
    s.human_pauses = len(pauses)
    tokens = run.get("tokens") or {}
    s.tokens = int(tokens.get("input", 0)) + int(tokens.get("output", 0))
    return s


def run_end_trigger(status: str, stats: RunStats, triggers: Sequence[str], costly_verifies: int,
                    costly_tokens: int) -> str | None:
    """The run-end trigger for a finished run, or None (Section 12.3)."""
    if status in ("failed", "stopped"):
        return status if status in triggers else None
    if status == "succeeded" and "costly" in triggers and (
            stats.human_pauses or stats.tier2_verdicts or stats.verify_runs >= costly_verifies
            or stats.tokens >= costly_tokens):
        return "costly"
    return None


def postmortem_key(run_id: str, trigger: str, suffix: str = "") -> str:
    """Idempotency key and workflow-ID suffix. All run-end triggers share one key: one evaluation per run."""
    if trigger in RUN_END_TRIGGERS or trigger == "skipped":
        return f"postmortem:{run_id}:end"
    return f"postmortem:{run_id}:{trigger}" + (f":{suffix}" if suffix else "")


# ---------------------------------------------------------------- the evidence pack


def fence(text: Any, limit: int = 600) -> str:
    """Untrusted text as data (Section 21). The closing tag cannot be forged from inside."""
    s = str(text or "").replace("</untrusted>", "</untrusted_>")
    if len(s) > limit:
        s = s[: limit // 2] + f" …[{len(s) - limit} chars]… " + s[-limit // 2:]
    return f"<untrusted>{s}</untrusted>"


def _compact(value: Any, limit: int = 300) -> str:
    s = json.dumps(value, default=str, sort_keys=True) if not isinstance(value, str) else value
    return s if len(s) <= limit else s[:limit] + "…"


def summarize_event(e: Mapping[str, Any], seen_errors: set[str]) -> str | None:
    """One timeline line for an event, or None to leave it out."""
    p = e.get("payload") or {}
    kind = e["kind"]
    if kind == "runs":
        parts = []
        if p.get("status"):
            parts.append(f"status={p['status']}")
        if (p.get("pause") or {}).get("kind"):
            pz = p["pause"]
            parts.append(f"PAUSE kind={pz.get('kind')} signal={pz.get('signal')} summary={_compact(pz.get('summary'))}")
        if p.get("error"):
            parts.append(f"error={fence(p['error'], 800)}")
        if p.get("lock_sha"):
            parts.append(f"lock_sha={p['lock_sha'][:12]}")
        return "run " + " ".join(parts) if parts else None
    if kind == "node_started":
        return f"node started (type {p.get('type')}, visit {p.get('visit')})"
    if kind == "node_outcome":
        o = p.get("outcome") or {}
        notes = o.get("notes") or ""
        reason = o.get("failure_reason") or ""
        keys = sorted((o.get("context_updates") or {}).keys())
        return (f"outcome {o.get('status')}" + (f" reason={fence(reason, 400)}" if reason else "")
                + (f" notes={fence(notes, 400)}" if notes else "") + (f" keys={keys}" if keys else ""))
    if kind == "tool_call":
        out = p.get("output") or ""
        failed = p.get("error") or (p.get("exit_code") not in (None, 0))
        args = p.get("args") or {}
        brief = args.get("command") or args.get("path") or args.get("pattern") or ""
        if not failed:
            if p.get("tool") in ("write_file", "edit_file"):
                return f"tool {p.get('tool')} {_compact(brief, 160)}"
            return None
        fp = normalize_error(out)[:200]
        if fp in seen_errors:
            return f"tool {p.get('tool')} {fence(brief, 200)} failed again (same error)"
        seen_errors.add(fp)
        return f"tool {p.get('tool')} {fence(brief, 300)} failed (exit {p.get('exit_code')}): {fence(out, 900)}"
    if kind == "tool_round":
        trips = p.get("trips") or []
        return f"tool round {p.get('round')} tripped {[t.get('signal') for t in trips]}" if trips else None
    if kind == "watchdog_events":
        return f"watchdog {p.get('signal')} signature={p.get('signature')} severity={p.get('severity')}"
    if kind == "judge_verdicts":
        return (f"verdict tier={p.get('tier')} action={p.get('action')} confidence={p.get('confidence')} "
                f"signal={p.get('signal')} message={fence(p.get('steering_message'), 400)}")
    if kind == "handoffs":
        pl = p.get("payload") or {}
        return f"handoff {p.get('kind')} action={pl.get('action')} message={fence(pl.get('message'), 400)}"
    if kind == "pause_answered":
        a = p.get("answer") or {}
        return f"human answered action={a.get('action')} message={fence(a.get('message'), 400)}"
    if kind == "check_red":
        cmds = [f"{c.get('name')}={c.get('exit_code')}" for c in p.get("commands") or []]
        return (f"CheckRed result={p.get('result')} baseline_failing={p.get('baseline_failing')} "
                f"passing={p.get('passing')} invalid={_compact(p.get('invalid'))} commands={cmds}")
    if kind == "verify":
        fails = [f"{f.get('kind')}:{f.get('id')}" for f in (p.get("failures") or [])][:20]
        first = (p.get("failures") or [{}])[0].get("output", "") if p.get("failures") else ""
        return (f"Verify ok={p.get('ok')} failing={fails} tamper={p.get('tamper')}"
                + (f" first_failure={fence(first, 700)}" if first else ""))
    if kind == "review_verdicts":
        f = [f"{x.get('severity')}: {x.get('message')}" for x in (p.get("findings") or [])][:10]
        return f"Review {p.get('decision')} findings={fence('; '.join(f), 900)}"
    if kind == "ci_results":
        return f"CI {p.get('result')} failures={fence(_compact(p.get('failures'), 900), 900)}"
    if kind in ("lock", "seal", "reserved_keys_dropped", "verdict_outcome", "forge_runs", "inbox_discarded"):
        return f"{kind} {_compact(p, 240)}"
    return None


@dataclass
class Pack:
    text: str
    event_ids: set[int]


def build_pack(run: Mapping[str, Any], events: Sequence[Mapping[str, Any]], context: Mapping[str, Any],
               budget: int = PACK_BUDGET) -> Pack:
    """The numbered timeline plus context sections. Lines carry their run_events id."""
    seen: set[str] = set()
    segments: list[list[tuple[int, str]]] = []
    current_node: object = object()
    for e in events:
        if e["kind"] == "postmortems":
            continue
        line = summarize_event(e, seen)
        if line is None:
            continue
        node = e.get("node_id")
        if node != current_node or not segments:
            segments.append([])
            current_node = node
        segments[-1].append((e["id"], f"#{e['id']} [{node or '-'}] {line}"))
    header = [
        f"Run {run['id']} ({run.get('mode')}, graph {run.get('graph_name')}): final status {run.get('status')}",
        f"Goal: {fence(run.get('goal'), 4000)}",
        f"Final reason: {fence(run.get('error') or '', 1500)}",
        f"Tokens: {json.dumps(run.get('tokens') or {})}",
    ]
    for title, value in context.items():
        if value:
            header.append(f"## {title}\n{value if isinstance(value, str) else json.dumps(value, default=str)}")
    head_text = "\n".join(header)

    def render(segs: list[list[tuple[int, str]]]) -> str:
        return head_text + "\n\n## Timeline\n" + "\n".join(line for seg in segs for _, line in seg)

    segs = [list(s) for s in segments]
    while len(render(segs).encode()) > budget:
        longest = max(range(len(segs)), key=lambda i: len(segs[i]), default=None)
        if longest is None or len(segs[longest]) <= 4:
            break
        seg = segs[longest]
        cut = max(1, (len(seg) - 4) // 2)
        mid = len(seg) // 2
        start = max(2, mid - cut // 2)
        omitted = seg[start:start + cut]
        marker = (-1, f"… {len(omitted)} events omitted …")
        segs[longest] = [*seg[:start], marker, *seg[start + cut:]]
    text = render(segs)
    if len(text.encode()) > budget:
        text = text.encode()[:budget].decode(errors="ignore") + "\n[pack truncated]"
    ids = {i for seg in segs for i, _ in seg if i >= 0 and f"#{i} " in text}
    return Pack(text=text, event_ids=ids)


# ---------------------------------------------------------------- lessons


def lesson_scope(kind: str, project_scope: str) -> str:
    return "global" if kind == "factory_change" else project_scope


def normalize_lesson_text(text: str) -> str:
    s = normalize_text(text).lower()
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def lesson_key(kind: str, scope: str, target: str | None, text: str) -> str:
    return short_hash(f"{kind}|{scope}|{target or ''}|{normalize_lesson_text(text)}", 32)


@dataclass
class Dropped:
    index: int
    kind: str
    text: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "kind": self.kind, "text": self.text[:500], "reason": self.reason}


def validate_lessons(lessons: Sequence[Lesson], event_ids: set[int], tripped: dict[str, str],
                     open_ids: set[int]) -> tuple[list[Lesson], list[Dropped]]:
    """`tripped` maps each signature that tripped in the run to its signal (Section 12.4)."""
    kept: list[Lesson] = []
    dropped: list[Dropped] = []
    for i, lesson in enumerate(lessons):
        reason = None
        if not lesson.text.strip():
            reason = "empty text"
        elif not lesson.evidence:
            reason = "cites no evidence"
        elif any(ev not in event_ids for ev in lesson.evidence):
            reason = f"cites events outside the pack: {sorted(set(lesson.evidence) - event_ids)}"
        elif lesson.kind == "memory":
            if not lesson.signature or lesson.signature not in tripped:
                reason = f"signature {lesson.signature!r} did not trip in this run"
            elif tripped[lesson.signature] in HUMAN_ONLY:
                reason = f"signal {tripped[lesson.signature]} is human-only"
            elif lesson.action not in MEMORY_ACTIONS:
                reason = f"action {lesson.action!r} is not allowed for a memory lesson"
            elif lesson.action == "steer" and not lesson.text.strip():
                reason = "a steer needs a message"
        elif lesson.kind == "factory_change" and lesson.target not in OVERLAY_TARGETS:
            reason = "factory_change without a valid target"
        if reason:
            dropped.append(Dropped(i, lesson.kind, lesson.text, reason))
            continue
        if lesson.same_as is not None and lesson.same_as not in open_ids:
            lesson = lesson.model_copy(update={"same_as": None})
        kept.append(lesson)
    return kept, dropped


# ---------------------------------------------------------------- overlays and notes


def overlay_section(overlays: Iterable[Mapping[str, Any]], target: str) -> str:
    texts = [o["text"].strip() for o in overlays if o.get("target") == target and o.get("text", "").strip()]
    if not texts:
        return ""
    return "## Local guidance\n" + "\n".join(f"- {t}" for t in texts)


def apply_overlays(prompt: str, overlays: Iterable[Mapping[str, Any]], target: str) -> str:
    section = overlay_section(overlays, target)
    return f"{prompt.rstrip()}\n\n{section}" if section else prompt


def overlay_snapshot(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": r["id"], "target": r["target"], "text": r["text"]} for r in rows if r.get("status") == "active"]


def note_marker(lesson_id: int) -> str:
    return f"<!-- factory:lesson:{lesson_id} -->"


def add_note(existing: str | None, lesson_id: int, text: str) -> str | None:
    """The notes file with the lesson appended, or None if it is already there."""
    marker = note_marker(lesson_id)
    body = existing if existing and existing.strip() else NOTES_HEADER
    if marker in body:
        return None
    note = " ".join(text.strip().split())
    return f"{body.rstrip()}\n\n- {note} {marker}\n"
