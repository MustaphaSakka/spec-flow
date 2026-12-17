"""M2 — schéma specification (Production SDD Engine)

Revision ID: 0002_m2_specification_engine
Revises: 0001_m1_github_integration
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_m2_specification_engine"
down_revision: str | Sequence[str] | None = "0001_m1_github_integration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "specification"


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {SCHEMA}")

    op.create_table(
        "scopes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_key", sa.String(128), nullable=False),
        sa.Column("change_key", sa.String(128), nullable=False),
        sa.Column("profile_key", sa.String(128), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("trace_revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_key", "change_key", name="uq_scopes_project_change"),
        sa.CheckConstraint("profile_version > 0", name="ck_scopes_profile_version_positive"),
        schema=SCHEMA,
    )
    op.create_table(
        "artifact_type_definitions",
        sa.Column("artifact_type", sa.String(64), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("schema_json", sa.Text(), nullable=False),
        sa.Column("allowed_producer_roles", _jsonb(), nullable=False),
        sa.Column("default_approval_mode", sa.String(32), nullable=False),
        sa.Column("required_upstream_types", _jsonb(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("artifact_type", "schema_version", name="uq_type_definitions_type_schema"),
        schema=SCHEMA,
    )
    op.create_table(
        "artifact_profiles",
        sa.Column("profile_key", sa.String(128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("required_types", _jsonb(), nullable=False),
        sa.Column("optional_types", _jsonb(), nullable=False),
        sa.Column("required_upstream", _jsonb(), nullable=False),
        sa.Column("approval_overrides", _jsonb(), nullable=False),
        sa.Column("semantic_review_required", sa.Boolean(), nullable=False),
        sa.Column("require_evidence", sa.Boolean(), nullable=False),
        sa.Column("rule_set_key", sa.String(128), nullable=False),
        sa.Column("rule_set_version", sa.Integer(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("profile_key", "version", name="uq_profiles_key_version"),
        schema=SCHEMA,
    )
    op.create_table(
        "validation_rule_sets",
        sa.Column("rule_set_key", sa.String(128), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("rules", _jsonb(), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("rule_set_key", "version", name="uq_rule_sets_key_version"),
        schema=SCHEMA,
    )
    op.create_table(
        "artifacts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "scope_id", sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.scopes.id", name="fk_artifacts_scope"), nullable=False
        ),
        sa.Column("artifact_type", sa.String(64), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("current_approved_version_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision > 0", name="ck_artifacts_revision_positive"),
        schema=SCHEMA,
    )
    op.create_index("ix_artifacts_scope_type", "artifacts", ["scope_id", "artifact_type"], schema=SCHEMA)
    op.create_table(
        "artifact_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "artifact_id",
            sa.Uuid(),
            sa.ForeignKey(f"{SCHEMA}.artifacts.id", name="fk_versions_artifact"),
            nullable=False,
        ),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(71), nullable=False),
        sa.Column("content_ref", sa.String(255), nullable=False),
        sa.Column("provenance", _jsonb(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("freshness", sa.String(16), nullable=False),
        sa.Column("supersedes_version_id", sa.Uuid(), nullable=True),
        sa.Column("upstream_refs", _jsonb(), nullable=False),
        sa.Column("latest_validation_report_id", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("validated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("superseded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stale_reason", sa.String(500), nullable=True),
        sa.Column("stale_upstream_ref", _jsonb(), nullable=True),
        sa.UniqueConstraint("artifact_id", "version_number", name="uq_versions_artifact_number"),
        sa.UniqueConstraint("artifact_id", "content_hash", name="uq_versions_artifact_hash"),
        sa.CheckConstraint("version_number > 0", name="ck_versions_number_positive"),
        sa.CheckConstraint("schema_version > 0", name="ck_versions_schema_positive"),
        schema=SCHEMA,
    )
    op.create_table(
        "approval_bindings",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "artifact_version_id",
            sa.Uuid(),
            sa.ForeignKey(f"{SCHEMA}.artifact_versions.id", name="fk_bindings_version", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("approval_ref", sa.String(128), nullable=False),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("decision", sa.String(32), nullable=False),
        sa.Column("approver_id", sa.String(128), nullable=True),
        sa.Column("content_hash", sa.String(71), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reason", sa.String(500), nullable=True),
        schema=SCHEMA,
    )
    op.create_index("ix_bindings_version", "approval_bindings", ["artifact_version_id"], schema=SCHEMA)
    op.create_table(
        "validation_reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_version_id", sa.Uuid(), nullable=False),
        sa.Column("target_ref", _jsonb(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("rule_set_version", sa.String(128), nullable=False),
        sa.Column("profile_version", sa.String(128), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("deterministic_findings", _jsonb(), nullable=False),
        sa.Column("semantic_advisory", _jsonb(), nullable=True),
        sa.Column("engine_version", sa.String(128), nullable=False),
        sa.Column("input_hashes", _jsonb(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    op.create_index("ix_validation_reports_version", "validation_reports", ["artifact_version_id"], schema=SCHEMA)
    op.create_table(
        "validation_findings",
        sa.Column(
            "report_id",
            sa.Uuid(),
            sa.ForeignKey(f"{SCHEMA}.validation_reports.id", name="fk_findings_report"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("code", sa.String(100), nullable=False),
        sa.Column("severity", sa.String(24), nullable=False),
        sa.Column("path", sa.String(500), nullable=False),
        sa.Column("message", sa.String(1000), nullable=False),
        sa.Column("blocking", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("report_id", "position"),
        schema=SCHEMA,
    )
    op.create_table(
        "external_references",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "scope_id", sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.scopes.id", name="fk_external_refs_scope"), nullable=False
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("external_id", sa.String(200), nullable=False),
        sa.Column("external_version", sa.String(200), nullable=False),
        sa.Column("content_hash", sa.String(71), nullable=False),
        sa.Column("source_context", sa.String(100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("scope_id", "kind", "external_id", "external_version", name="uq_external_refs_key"),
        schema=SCHEMA,
    )
    op.create_table(
        "trace_links",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "scope_id", sa.Uuid(), sa.ForeignKey(f"{SCHEMA}.scopes.id", name="fk_trace_links_scope"), nullable=False
        ),
        sa.Column("from_node", _jsonb(), nullable=False),
        sa.Column("to_node", _jsonb(), nullable=False),
        sa.Column("relation", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("retracted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retraction_reason", sa.String(500), nullable=True),
        sa.UniqueConstraint("scope_id", "idempotency_key", name="uq_trace_links_scope_idempotency"),
        schema=SCHEMA,
    )
    op.create_index("ix_trace_links_scope", "trace_links", ["scope_id"], schema=SCHEMA)
    op.create_table(
        "trace_elements",
        sa.Column(
            "artifact_version_id",
            sa.Uuid(),
            sa.ForeignKey(f"{SCHEMA}.artifact_versions.id", name="fk_trace_elements_version", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("element_kind", sa.String(32), nullable=False),
        sa.Column("element_key", sa.String(128), nullable=False),
        sa.PrimaryKeyConstraint("artifact_version_id", "element_kind", "element_key"),
        schema=SCHEMA,
    )
    op.create_table(
        "sdd_commands",
        sa.Column("idempotency_key", sa.String(128), primary_key=True),
        sa.Column("command_type", sa.String(100), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("payload_hash", sa.String(71), nullable=False),
        sa.Column("result", _jsonb(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    op.create_table(
        "sdd_events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("aggregate_type", sa.String(100), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(100), nullable=False),
        sa.Column("schema_version", sa.String(20), nullable=False),
        sa.Column("payload", _jsonb(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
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
        schema=SCHEMA,
    )
    op.create_index("ix_outbox_events_unpublished", "outbox_events", ["published_at"], schema=SCHEMA)
    op.create_table(
        "audit_log",
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("action", sa.String(100), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("outcome", sa.String(64), nullable=False),
        sa.Column("details", _jsonb(), nullable=False),
        sa.Column("previous_hash", sa.String(128), nullable=False),
        sa.Column("entry_hash", sa.String(128), nullable=False),
        sa.UniqueConstraint("id", name="uq_audit_log_id"),
        sa.UniqueConstraint("entry_hash", name="uq_audit_log_entry_hash"),
        schema=SCHEMA,
    )


def downgrade() -> None:
    for table in (
        "audit_log",
        "outbox_events",
        "sdd_events",
        "sdd_commands",
        "trace_elements",
        "trace_links",
        "external_references",
        "validation_findings",
        "validation_reports",
        "approval_bindings",
        "artifact_versions",
        "artifacts",
        "validation_rule_sets",
        "artifact_profiles",
        "artifact_type_definitions",
        "scopes",
    ):
        op.drop_table(table, schema=SCHEMA)
    op.execute(f"DROP SCHEMA IF EXISTS {SCHEMA}")
