from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA = "workflow"

metadata = MetaData(schema=SCHEMA)

workflow_runs = Table(
    "workflow_runs",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("repository_id", BigInteger, nullable=False),
    Column("issue_number", Integer, nullable=False),
    Column("source_intake_id", Uuid(as_uuid=True), nullable=True),
    Column("source_delivery_id", String(128), nullable=True),
    Column("request_event_id", Uuid(as_uuid=True), nullable=False),
    Column("request_idempotency_key", String(200), nullable=False),
    Column("scope_id", Uuid(as_uuid=True), nullable=False),
    Column("state", String(32), nullable=False),
    Column("cycle", Integer, nullable=False),
    Column("previous_workflow_run_id", Uuid(as_uuid=True), nullable=True),
    Column("revision", Integer, nullable=False),
    Column("correlation_id", String(128), nullable=False),
    Column("policy_version", String(64), nullable=True),
    Column("risk_level", String(32), nullable=True),
    Column("iteration_counts", JSONB, nullable=False),
    Column("feedback", JSONB, nullable=True),
    Column("issue_context", JSONB, nullable=True),
    Column("limits", JSONB, nullable=False),
    Column("terminal_reason", String(500), nullable=True),
    Column("escalation_reason", String(500), nullable=True),
    Column("suspended_at", DateTime(timezone=True), nullable=True),
    Column("terminal_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("request_event_id", name="uq_workflow_runs_request_event"),
    UniqueConstraint("request_idempotency_key", name="uq_workflow_runs_request_idempotency"),
    CheckConstraint("repository_id > 0", name="ck_workflow_runs_repository_positive"),
    CheckConstraint("issue_number > 0", name="ck_workflow_runs_issue_positive"),
    CheckConstraint("cycle > 0", name="ck_workflow_runs_cycle_positive"),
    CheckConstraint("revision > 0", name="ck_workflow_runs_revision_positive"),
    Index(
        "uq_workflow_runs_active_issue",
        "repository_id",
        "issue_number",
        unique=True,
        postgresql_where=text("state NOT IN ('COMPLETED','FAILED','CANCELLED')"),
    ),
    Index("ix_workflow_runs_scope", "scope_id"),
    Index("ix_workflow_runs_state", "state"),
)

workflow_steps = Table(
    "workflow_steps",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "workflow_run_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.workflow_runs.id", name="fk_steps_run", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("step_name", String(64), nullable=False),
    Column("state", String(16), nullable=False),
    Column("attempt", Integer, nullable=False),
    Column("max_attempts", Integer, nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("lease_owner", String(128), nullable=True),
    Column("lease_epoch", Integer, nullable=False, default=0),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("next_attempt_at", DateTime(timezone=True), nullable=True),
    Column("last_error_code", String(100), nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("workflow_run_id", "step_name", "attempt", name="uq_steps_run_name_attempt"),
    UniqueConstraint("idempotency_key", name="uq_steps_idempotency_key"),
    Index(
        "uq_workflow_active_step",
        "workflow_run_id",
        unique=True,
        postgresql_where=text("state IN ('PENDING','LEASED')"),
    ),
    Index("ix_workflow_steps_claim", "state", "next_attempt_at"),
    Index("ix_workflow_steps_lease", "state", "lease_expires_at"),
)

step_attempts = Table(
    "step_attempts",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "step_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.workflow_steps.id", name="fk_attempts_step", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("attempt_number", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("lease_owner", String(128), nullable=True),
    Column("lease_epoch", Integer, nullable=False, default=0),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("next_attempt_at", DateTime(timezone=True), nullable=True),
    Column("started_at", DateTime(timezone=True), nullable=True),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("last_error_code", String(100), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("step_id", "attempt_number", name="uq_step_attempts_step_attempt"),
)

workflow_transitions = Table(
    "workflow_transitions",
    metadata,
    Column("sequence", BigInteger, primary_key=True, autoincrement=True),
    Column(
        "workflow_run_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.workflow_runs.id", name="fk_transitions_run", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("trigger", String(100), nullable=False),
    Column("from_state", String(32), nullable=False),
    Column("to_state", String(32), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("correlation_id", String(128), nullable=False),
    Column("reason_code", String(200), nullable=True),
    Column("details", JSONB, nullable=False),
    Index("ix_workflow_transitions_run", "workflow_run_id", "sequence"),
)

workflow_commands = Table(
    "workflow_commands",
    metadata,
    Column("idempotency_key", String(128), primary_key=True),
    Column("command_type", String(100), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("payload_hash", String(71), nullable=False),
    Column("result", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

outbox_events = Table(
    "outbox_events",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("aggregate_type", String(100), nullable=False),
    Column("aggregate_id", Uuid(as_uuid=True), nullable=False),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", String(20), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=True),
    Column("attempts", Integer, nullable=False, default=0),
    Index("ix_workflow_outbox_unpublished", "published_at"),
)

artifact_scope_index = Table(
    "artifact_scope_index",
    metadata,
    Column("artifact_id", Uuid(as_uuid=True), primary_key=True),
    Column("scope_id", Uuid(as_uuid=True), nullable=False),
    Column("artifact_type", String(64), nullable=False),
    Column("resolved_at", DateTime(timezone=True), nullable=False),
)

_ = Boolean
