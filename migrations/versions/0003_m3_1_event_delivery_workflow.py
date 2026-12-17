"""M3.1 — schémas eventing et workflow

Revision ID: 0003_m3_1_event_delivery_workflow
Revises: 0002_m2_specification_engine
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_m3_1_eventing_workflow"
down_revision: str | Sequence[str] | None = "0002_m2_specification_engine"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EVENTING = "eventing"
WORKFLOW = "workflow"


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {EVENTING}")
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {WORKFLOW}")

    op.create_table(
        "inbox_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("consumer_name", sa.String(128), nullable=False),
        sa.Column("source_module", sa.String(64), nullable=False),
        sa.Column("source_event_id", sa.Uuid(), nullable=False),
        sa.Column("envelope_version", sa.String(8), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("schema_version", sa.String(20), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("aggregate_type", sa.String(100), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("correlation_id", sa.String(128), nullable=False),
        sa.Column("causation_id", sa.String(128), nullable=True),
        sa.Column("payload", _jsonb(), nullable=False),
        sa.Column("payload_hash", sa.String(71), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_owner", sa.String(128), nullable=True),
        sa.Column("lease_epoch", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(100), nullable=True),
        sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("consumer_name", "source_module", "source_event_id", name="uq_inbox_consumer_event"),
        schema=EVENTING,
    )
    op.create_index("ix_inbox_claim", "inbox_messages", ["consumer_name", "status", "next_attempt_at"], schema=EVENTING)
    op.create_index("ix_inbox_lease_expiry", "inbox_messages", ["status", "lease_expires_at"], schema=EVENTING)
    op.create_table(
        "dead_letters",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("inbox_message_id", sa.Uuid(), nullable=False),
        sa.Column("consumer_name", sa.String(128), nullable=False),
        sa.Column("source_module", sa.String(64), nullable=False),
        sa.Column("source_event_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("schema_version", sa.String(20), nullable=False),
        sa.Column("payload", _jsonb(), nullable=False),
        sa.Column("failure_code", sa.String(100), nullable=False),
        sa.Column("failure_message", sa.String(500), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("failed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("replayed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("replay_count", sa.Integer(), nullable=False),
        schema=EVENTING,
    )
    op.create_index("ix_dead_letters_unresolved", "dead_letters", ["replayed_at"], schema=EVENTING)
    op.create_table(
        "relay_attempts",
        sa.Column("source_module", sa.String(64), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_error_code", sa.String(100), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("source_module", "event_id"),
        schema=EVENTING,
    )
    op.create_table(
        "subscriptions",
        sa.Column("consumer_name", sa.String(128), nullable=False),
        sa.Column("source_module", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("schema_version", sa.String(20), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("consumer_name", "source_module", "event_type"),
        schema=EVENTING,
    )
    op.create_table(
        "replay_commands",
        sa.Column("idempotency_key", sa.String(128), primary_key=True),
        sa.Column("dead_letter_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("result", _jsonb(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema=EVENTING,
    )
    op.create_table(
        "audit_log",
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("details", _jsonb(), nullable=False),
        sa.UniqueConstraint("id", name="uq_eventing_audit_id"),
        schema=EVENTING,
    )

    op.create_table(
        "workflow_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("issue_number", sa.Integer(), nullable=False),
        sa.Column("source_intake_id", sa.Uuid(), nullable=True),
        sa.Column("source_delivery_id", sa.String(128), nullable=True),
        sa.Column("request_event_id", sa.Uuid(), nullable=False),
        sa.Column("request_idempotency_key", sa.String(200), nullable=False),
        sa.Column("scope_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(32), nullable=False),
        sa.Column("cycle", sa.Integer(), nullable=False),
        sa.Column("previous_workflow_run_id", sa.Uuid(), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("correlation_id", sa.String(128), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=True),
        sa.Column("risk_level", sa.String(32), nullable=True),
        sa.Column("iteration_counts", _jsonb(), nullable=False),
        sa.Column("limits", _jsonb(), nullable=False),
        sa.Column("terminal_reason", sa.String(500), nullable=True),
        sa.Column("escalation_reason", sa.String(500), nullable=True),
        sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("terminal_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("request_event_id", name="uq_workflow_runs_request_event"),
        sa.UniqueConstraint("request_idempotency_key", name="uq_workflow_runs_request_idempotency"),
        sa.CheckConstraint("repository_id > 0", name="ck_workflow_runs_repository_positive"),
        sa.CheckConstraint("issue_number > 0", name="ck_workflow_runs_issue_positive"),
        sa.CheckConstraint("cycle > 0", name="ck_workflow_runs_cycle_positive"),
        sa.CheckConstraint("revision > 0", name="ck_workflow_runs_revision_positive"),
        schema=WORKFLOW,
    )
    op.create_index(
        "uq_workflow_runs_active_issue",
        "workflow_runs",
        ["repository_id", "issue_number"],
        unique=True,
        schema=WORKFLOW,
        postgresql_where=sa.text("state NOT IN ('COMPLETED','FAILED','CANCELLED')"),
    )
    op.create_index("ix_workflow_runs_scope", "workflow_runs", ["scope_id"], schema=WORKFLOW)
    op.create_index("ix_workflow_runs_state", "workflow_runs", ["state"], schema=WORKFLOW)

    op.create_table(
        "workflow_steps",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "workflow_run_id",
            sa.Uuid(),
            sa.ForeignKey(f"{WORKFLOW}.workflow_runs.id", name="fk_steps_run", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("step_name", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("lease_owner", sa.String(128), nullable=True),
        sa.Column("lease_epoch", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(100), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workflow_run_id", "step_name", "attempt", name="uq_steps_run_name_attempt"),
        sa.UniqueConstraint("idempotency_key", name="uq_steps_idempotency_key"),
        schema=WORKFLOW,
    )
    op.create_index(
        "uq_workflow_active_step",
        "workflow_steps",
        ["workflow_run_id"],
        unique=True,
        schema=WORKFLOW,
        postgresql_where=sa.text("state IN ('PENDING','LEASED')"),
    )
    op.create_index("ix_workflow_steps_claim", "workflow_steps", ["state", "next_attempt_at"], schema=WORKFLOW)
    op.create_index("ix_workflow_steps_lease", "workflow_steps", ["state", "lease_expires_at"], schema=WORKFLOW)

    op.create_table(
        "step_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "step_id",
            sa.Uuid(),
            sa.ForeignKey(f"{WORKFLOW}.workflow_steps.id", name="fk_attempts_step", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("lease_owner", sa.String(128), nullable=True),
        sa.Column("lease_epoch", sa.Integer(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("step_id", "attempt_number", name="uq_step_attempts_step_attempt"),
        schema=WORKFLOW,
    )
    op.create_table(
        "workflow_transitions",
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "workflow_run_id",
            sa.Uuid(),
            sa.ForeignKey(f"{WORKFLOW}.workflow_runs.id", name="fk_transitions_run", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("trigger", sa.String(100), nullable=False),
        sa.Column("from_state", sa.String(32), nullable=False),
        sa.Column("to_state", sa.String(32), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("correlation_id", sa.String(128), nullable=False),
        sa.Column("reason_code", sa.String(200), nullable=True),
        sa.Column("details", _jsonb(), nullable=False),
        schema=WORKFLOW,
    )
    op.create_index(
        "ix_workflow_transitions_run", "workflow_transitions", ["workflow_run_id", "sequence"], schema=WORKFLOW
    )
    op.create_table(
        "workflow_commands",
        sa.Column("idempotency_key", sa.String(128), primary_key=True),
        sa.Column("command_type", sa.String(100), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("payload_hash", sa.String(71), nullable=False),
        sa.Column("result", _jsonb(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema=WORKFLOW,
    )
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("aggregate_type", sa.String(100), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("schema_version", sa.String(20), nullable=False),
        sa.Column("payload", _jsonb(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        schema=WORKFLOW,
    )
    op.create_index("ix_workflow_outbox_unpublished", "outbox_events", ["published_at"], schema=WORKFLOW)
    op.create_table(
        "artifact_scope_index",
        sa.Column("artifact_id", sa.Uuid(), primary_key=True),
        sa.Column("scope_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_type", sa.String(64), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=False),
        schema=WORKFLOW,
    )


def downgrade() -> None:
    for table in (
        "artifact_scope_index",
        "outbox_events",
        "workflow_commands",
        "workflow_transitions",
        "step_attempts",
        "workflow_steps",
        "workflow_runs",
    ):
        op.drop_table(table, schema=WORKFLOW)
    for table in (
        "audit_log",
        "replay_commands",
        "subscriptions",
        "relay_attempts",
        "dead_letters",
        "inbox_messages",
    ):
        op.drop_table(table, schema=EVENTING)
    op.execute(f"DROP SCHEMA IF EXISTS {WORKFLOW}")
    op.execute(f"DROP SCHEMA IF EXISTS {EVENTING}")
