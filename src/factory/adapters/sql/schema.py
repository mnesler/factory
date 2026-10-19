"""Factory's application tables (spec Section 18.2), defined once with portable types."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    TypeDecorator,
    UniqueConstraint,
)

metadata = MetaData()


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC timestamps on both backends."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if isinstance(value, str):
            value = datetime.fromisoformat(value)
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


def idem() -> Column:
    return Column("idem_key", String(512), nullable=False, unique=True)


runs = Table(
    "runs", metadata,
    Column("id", String(255), primary_key=True),
    Column("mode", String(32), nullable=False),
    Column("goal", Text, nullable=False),
    Column("graph_name", String(128), nullable=False),
    Column("status", String(32), nullable=False),
    Column("models", JSON, nullable=False, default=dict),
    Column("repo_path", Text),
    Column("lock_sha", String(64)),
    Column("round", Integer, nullable=False, default=0),
    Column("round_cap", Integer, nullable=False, default=5),
    Column("created_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime),
    Column("workflow_id", String(255), nullable=False),
    Column("options", JSON, nullable=False, default=dict),
    Column("current_node", String(128)),
    Column("base_sha", String(64)),
    Column("head_sha", String(64)),
    Column("pause", JSON),
    Column("tokens", JSON, nullable=False, default=dict),
    Column("error", Text),
    Column("app_version", String(64)),
    idem(),
)

run_events = Table(
    "run_events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), index=True),
    Column("node_id", String(128)),
    Column("kind", String(64), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    idem(),
)

handoffs = Table(
    "handoffs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), nullable=False),
    Column("from_node", String(128)),
    Column("to_node", String(128)),
    Column("kind", String(32), nullable=False),
    Column("payload", JSON, nullable=False),
    Column("status", String(32), nullable=False, default="pending"),
    Column("created_at", UTCDateTime, nullable=False),
    Column("delivered_at", UTCDateTime),
    Column("acted_on_at", UTCDateTime),
    idem(),
    Index("ix_handoffs_run_status", "run_id", "status"),
)

watchdog_events = Table(
    "watchdog_events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), nullable=False, index=True),
    Column("node_id", String(128)),
    Column("signal", String(64), nullable=False),
    Column("signature", String(255), nullable=False),
    Column("severity", Integer, nullable=False, default=1),
    Column("raw_window", JSON, nullable=False),
    Column("suppressed", Boolean, nullable=False, default=False),
    Column("round", Integer),
    Column("created_at", UTCDateTime, nullable=False),
    idem(),
)

judge_verdicts = Table(
    "judge_verdicts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), nullable=False, index=True),
    Column("node_id", String(128)),
    Column("watchdog_event_id", Integer, ForeignKey("watchdog_events.id")),
    Column("tier", Integer, nullable=False),
    Column("verdict", JSON, nullable=False),
    Column("action", String(32), nullable=False),
    Column("confidence", Float),
    Column("steering_message", Text),
    Column("model_used", String(255)),
    Column("memory_ids_used", JSON, nullable=False, default=list),
    Column("applied", Boolean, nullable=False, default=False),
    Column("outcome", String(32)),
    Column("outcome_at", UTCDateTime),
    Column("signal", String(64)),
    Column("signature", String(255)),
    Column("scope", String(255)),
    Column("observe", JSON),
    Column("created_at", UTCDateTime, nullable=False),
    idem(),
)

memory = Table(
    "memory", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("scope", String(255), nullable=False),
    Column("signature", String(255), nullable=False),
    Column("signal", String(64), nullable=False),
    Column("fingerprint_text", Text, nullable=False, default=""),
    Column("resolution", JSON, nullable=False),
    Column("status", String(32), nullable=False),
    Column("successes", Integer, nullable=False, default=0),
    Column("failures", Integer, nullable=False, default=0),
    Column("source_run_id", String(255)),
    Column("source_node_id", String(128)),
    Column("created_at", UTCDateTime, nullable=False),
    Column("last_confirmed_at", UTCDateTime),
    idem(),
    UniqueConstraint("scope", "signature", name="uq_memory_scope_signature"),
)

forge_runs = Table(
    "forge_runs", metadata,
    Column("run_id", String(255), primary_key=True),
    Column("repo", String(255), nullable=False),
    Column("issue_number", Integer, nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("branch", String(255), nullable=False),
    Column("base_branch", String(255)),
    Column("pr_number", Integer),
    Column("last_pushed_sha", String(64)),
    Column("sealed_sha", String(64)),
    Column("merged_sha", String(64)),
    Column("state", String(32), nullable=False, default="active"),
    idem(),
    Index("ix_forge_runs_issue", "repo", "issue_number"),
)

forge_deliveries = Table(
    "forge_deliveries", metadata,
    Column("delivery_id", String(255), primary_key=True),
    Column("repo", String(255)),
    Column("event", String(64)),
    Column("received_at", UTCDateTime, nullable=False),
    Column("processed_at", UTCDateTime),
    idem(),
)

forge_cursors = Table(
    "forge_cursors", metadata,
    Column("repo", String(255), primary_key=True),
    Column("last_comment_id", Integer, nullable=False, default=0),
    Column("updated_at", UTCDateTime, nullable=False),
    idem(),
)

review_verdicts = Table(
    "review_verdicts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), nullable=False, index=True),
    Column("sha", String(64), nullable=False),
    Column("decision", String(32), nullable=False),
    Column("findings", JSON, nullable=False),
    Column("rationale", Text),
    Column("model_used", String(255)),
    Column("created_at", UTCDateTime, nullable=False),
    idem(),
)

ci_results = Table(
    "ci_results", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), nullable=False, index=True),
    Column("sha", String(64), nullable=False),
    Column("pipeline", String(64)),
    Column("result", String(32), nullable=False),
    Column("failures", JSON, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    idem(),
)

deployments = Table(
    "deployments", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("app", String(255), nullable=False),
    Column("environment", String(64), nullable=False),
    Column("git_sha", String(64), nullable=False),
    Column("digest", String(255)),
    Column("revision", String(255)),
    Column("status", String(32), nullable=False),
    Column("pr_number", Integer),
    Column("run_id", String(255)),
    Column("issue_number", Integer),
    Column("created_at", UTCDateTime, nullable=False),
    idem(),
)

incidents = Table(
    "incidents", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("fingerprint", String(255), nullable=False, index=True),
    Column("repo", String(255)),
    Column("issue_number", Integer),
    Column("severity", String(32)),
    Column("source_run_id", String(255)),
    Column("status", String(32), nullable=False),
    Column("first_seen_at", UTCDateTime, nullable=False),
    Column("last_seen_at", UTCDateTime, nullable=False),
    Column("occurrences", Integer, nullable=False, default=1),
    Column("alert", JSON),
    Column("report", JSON),
    Column("suspected", JSON),
    Column("fix_run_id", String(255)),
    Column("resolved_at", UTCDateTime),
    idem(),
)

postmortems = Table(
    "postmortems", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), nullable=False, index=True),
    Column("trigger", String(32), nullable=False),
    Column("incident_id", Integer),
    Column("status", String(32), nullable=False),  # skipped | pending | done | error
    Column("outcome_quality", String(32)),
    Column("root_cause", String(32)),
    Column("first_bad_event", Integer),
    Column("narrative", Text),
    Column("lesson_ids", JSON, nullable=False, default=list),
    Column("dropped", JSON, nullable=False, default=list),
    Column("model_used", String(255)),
    Column("error", Text),
    Column("created_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime),
    idem(),
)

lessons = Table(
    "lessons", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("kind", String(32), nullable=False),  # memory | project_note | factory_change | environment
    Column("scope", String(255), nullable=False),
    Column("repo", Text),  # forge OWNER/REPO, or the local repository path
    Column("target", String(64)),
    Column("text", Text, nullable=False),
    Column("key", String(64), nullable=False, index=True),
    Column("status", String(32), nullable=False),  # proposed | accepted | rejected | applied
    Column("occurrences", Integer, nullable=False, default=1),
    Column("run_ids", JSON, nullable=False, default=list),
    Column("evidence", JSON, nullable=False, default=list),
    Column("signature", String(255)),
    Column("action", String(32)),
    Column("result", JSON),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime),
    Column("decided_at", UTCDateTime),
    Column("decided_by", String(255)),
    idem(),
)

prompt_overlays = Table(
    "prompt_overlays", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("target", String(64), nullable=False),
    Column("text", Text, nullable=False),
    Column("status", String(32), nullable=False),  # active | disabled
    Column("lesson_id", Integer),
    Column("created_at", UTCDateTime, nullable=False),
    Column("disabled_at", UTCDateTime),
    idem(),
)

# One row per model response: which OpenRouter host served it and how it ended, for spotting bad hosts.
model_requests = Table(
    "model_requests", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(255), index=True),
    Column("role", String(64)),
    Column("model", String(255), nullable=False),
    Column("provider", String(128)),
    Column("finish_reason", String(32)),  # PydanticAI's: stop, length, tool_call, content_filter, error
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("max_output", Integer),  # the output cap that applied: the one sent, else the host's; null before caps
    Column("cost", Float),  # USD, as billed by OpenRouter
    Column("duration_ms", Integer),
    Column("generation_id", String(255)),
    Column("created_at", UTCDateTime, nullable=False, index=True),
    idem(),
)

# Tables whose rows belong to a run: every write also appends a run_events row in the same transaction.
RUN_TABLES = {
    "runs": "id", "handoffs": "run_id", "watchdog_events": "run_id", "judge_verdicts": "run_id",
    "review_verdicts": "run_id", "ci_results": "run_id", "forge_runs": "run_id", "postmortems": "run_id",
}
