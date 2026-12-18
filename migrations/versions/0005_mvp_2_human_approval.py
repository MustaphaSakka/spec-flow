"""MVP-2 — human approval persistence (schéma approval)

Revision ID: 0005_mvp_2_human_approval
Revises: 0004_mvp_1_workflow_feedback
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_mvp_2_human_approval"
down_revision: str | Sequence[str] | None = "0004_mvp_1_workflow_feedback"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "approval"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")
    op.create_table(
        "approval_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workflow_step_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("workflow_step_name", sa.String(64), nullable=False),
        sa.Column("gate_type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("scope_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("artifact_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("artifact_type", sa.String(64), nullable=True),
        sa.Column("artifact_version", sa.Integer(), nullable=True),
        sa.Column("artifact_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("content_hash", sa.String(71), nullable=True),
        sa.Column("schema_version", sa.Integer(), nullable=True),
        sa.Column("correlation_id", sa.String(128), nullable=False),
        sa.Column("requested_by", sa.String(128), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("request_hash", sa.String(71), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("idempotency_key", name="uq_approval_requests_idempotency_key"),
        sa.CheckConstraint("gate_type IN ('SPEC', 'PLAN', 'PR')", name="ck_approval_requests_gate_type"),
        sa.CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED')", name="ck_approval_requests_status"),
        sa.CheckConstraint(
            "(gate_type = 'PR' AND scope_id IS NULL AND artifact_id IS NULL AND artifact_type IS NULL "
            "AND artifact_version IS NULL AND artifact_version_id IS NULL AND content_hash IS NULL "
            "AND schema_version IS NULL) OR (gate_type IN ('SPEC', 'PLAN') AND scope_id IS NOT NULL "
            "AND artifact_id IS NOT NULL AND artifact_type = CASE gate_type WHEN 'SPEC' "
            "THEN 'FUNCTIONAL_SPECIFICATION' ELSE 'IMPLEMENTATION_PLAN' END AND artifact_version > 0 "
            "AND artifact_version_id IS NOT NULL AND content_hash IS NOT NULL "
            "AND content_hash ~ '^sha256:[0-9a-f]{64}$' AND schema_version > 0)",
            name="ck_approval_requests_target_shape",
        ),
        sa.CheckConstraint(
            "(status = 'PENDING' AND decided_at IS NULL) "
            "OR (status IN ('APPROVED', 'REJECTED') AND decided_at IS NOT NULL)",
            name="ck_approval_requests_decided_shape",
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_approval_requests_status_created",
        "approval_requests",
        ["status", "created_at"],
        schema=SCHEMA,
    )
    op.create_index("ix_approval_requests_workflow", "approval_requests", ["workflow_run_id"], schema=SCHEMA)

    op.create_table(
        "approval_decisions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.approval_requests.id", name="fk_approval_decisions_request", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("operator_id", sa.String(128), nullable=False),
        sa.Column("operator_roles", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("request_id", name="uq_approval_decisions_request"),
        sa.CheckConstraint("decision IN ('APPROVED', 'REJECTED')", name="ck_approval_decisions_decision"),
        sa.CheckConstraint("operator_id <> 'simulated-approver'", name="ck_approval_decisions_real_operator"),
        sa.CheckConstraint("length(btrim(operator_id)) > 0", name="ck_approval_decisions_operator_not_blank"),
        schema=SCHEMA,
    )

    op.create_table(
        "approval_history",
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column(
            "request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.approval_requests.id", name="fk_approval_history_request", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("actor_kind", sa.String(16), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("status_from", sa.String(16), nullable=True),
        sa.Column("status_to", sa.String(16), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_approval_history_request", "approval_history", ["request_id", "sequence"], schema=SCHEMA)

    op.create_table(
        "approval_commands",
        sa.Column("idempotency_key", sa.String(200), primary_key=True),
        sa.Column("command_type", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("payload_hash", sa.String(71), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )

    op.create_table(
        "outbox_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("aggregate_type", sa.String(100), nullable=False),
        sa.Column("aggregate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("schema_version", sa.String(20), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.create_index("ix_approval_outbox_unpublished", "outbox_events", ["published_at"], schema=SCHEMA)

    op.execute(
        f"""
        CREATE OR REPLACE FUNCTION {SCHEMA}.reject_immutable_mutation()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% rows are immutable', TG_TABLE_NAME;
        END;
        $$;
        """
    )
    for table in ("approval_decisions", "approval_history"):
        op.execute(
            f"""
            CREATE TRIGGER trg_{table}_immutable
            BEFORE UPDATE OR DELETE ON {SCHEMA}.{table}
            FOR EACH ROW EXECUTE FUNCTION {SCHEMA}.reject_immutable_mutation();
            """
        )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS trg_approval_history_immutable ON {SCHEMA}.approval_history")
    op.execute(f"DROP TRIGGER IF EXISTS trg_approval_decisions_immutable ON {SCHEMA}.approval_decisions")
    op.execute(f"DROP FUNCTION IF EXISTS {SCHEMA}.reject_immutable_mutation()")
    for table in (
        "outbox_events",
        "approval_commands",
        "approval_history",
        "approval_decisions",
        "approval_requests",
    ):
        op.drop_table(table, schema=SCHEMA)
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA}")
