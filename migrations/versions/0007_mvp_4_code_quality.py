"""MVP-4 — code_repository (workspaces/commits) et quality_review (exécutions/preuves)

Revision ID: 0007_mvp_4_code_quality
Revises: 0006_mvp_3_issue_context
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_mvp_4_code_quality"
down_revision: str | Sequence[str] | None = "0006_mvp_3_issue_context"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CODE_SCHEMA = "code_repository"
QUALITY_SCHEMA = "quality_review"


def upgrade() -> None:
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {CODE_SCHEMA}")
    op.execute(f"CREATE SCHEMA IF NOT EXISTS {QUALITY_SCHEMA}")

    op.create_table(
        "registered_repositories",
        sa.Column("repository_id", sa.BigInteger(), primary_key=True),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("clone_source", sa.String(1000), nullable=False),
        sa.Column("default_branch", sa.String(200), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("repository_id > 0", name="ck_registered_repositories_id_positive"),
        sa.UniqueConstraint("full_name", name="uq_registered_repositories_full_name"),
        schema=CODE_SCHEMA,
    )

    op.create_table(
        "repository_workspaces",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_full_name", sa.String(200), nullable=False),
        sa.Column("base_branch", sa.String(200), nullable=False),
        sa.Column("base_commit_sha", sa.String(64), nullable=True),
        sa.Column("branch_name", sa.String(200), nullable=False),
        sa.Column("workspace_ref", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("head_commit_sha", sa.String(64), nullable=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleanup_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cleaned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("failure_code", sa.String(100), nullable=True),
        sa.UniqueConstraint("workflow_run_id", name="uq_repository_workspaces_workflow"),
        sa.UniqueConstraint("branch_name", name="uq_repository_workspaces_branch"),
        sa.UniqueConstraint("workspace_ref", name="uq_repository_workspaces_ref"),
        sa.CheckConstraint(
            "status IN ('CREATING', 'READY', 'ACTIVE', 'COMPLETED', 'FAILED', 'CLEANUP_PENDING', 'CLEANED')",
            name="ck_repository_workspaces_status",
        ),
        sa.CheckConstraint("revision > 0", name="ck_repository_workspaces_revision_positive"),
        schema=CODE_SCHEMA,
    )
    op.create_index("ix_repository_workspaces_status", "repository_workspaces", ["status"], schema=CODE_SCHEMA)

    op.create_table(
        "workspace_commits",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                f"{CODE_SCHEMA}.repository_workspaces.id",
                name="fk_workspace_commits_workspace",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("branch_name", sa.String(200), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("parent_commit_sha", sa.String(64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("task_keys", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("agent_role", sa.String(100), nullable=False),
        sa.Column("files_changed", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("change_hash", sa.String(71), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("workspace_id", "idempotency_key", name="uq_workspace_commits_idempotency"),
        sa.UniqueConstraint("workspace_id", "commit_sha", name="uq_workspace_commits_sha"),
        schema=CODE_SCHEMA,
    )
    op.create_index("ix_workspace_commits_workflow", "workspace_commits", ["workflow_run_id"], schema=CODE_SCHEMA)

    op.create_table(
        "test_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("command_id", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("exit_code", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        sa.Column("tests_total", sa.Integer(), nullable=True),
        sa.Column("tests_passed", sa.Integer(), nullable=True),
        sa.Column("tests_failed", sa.Integer(), nullable=True),
        sa.Column("tests_skipped", sa.Integer(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("stdout_excerpt", sa.Text(), nullable=False),
        sa.Column("stderr_excerpt", sa.Text(), nullable=False),
        sa.Column("error_code", sa.String(100), nullable=True),
        sa.Column("evidence_bundle_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("test_external_id", sa.String(200), nullable=False),
        sa.Column("test_content_hash", sa.String(71), nullable=False),
        sa.Column("evidence_external_id", sa.String(200), nullable=False),
        sa.Column("evidence_content_hash", sa.String(71), nullable=False),
        sa.Column("policy_version", sa.String(100), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("result_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("idempotency_key", name="uq_quality_test_runs_idempotency"),
        sa.CheckConstraint("outcome IN ('PASS', 'FAIL', 'BLOCKED', 'ERROR')", name="ck_quality_test_runs_outcome"),
        schema=QUALITY_SCHEMA,
    )
    op.create_index("ix_quality_test_runs_workflow", "test_runs", ["workflow_run_id"], schema=QUALITY_SCHEMA)
    op.create_index(
        "ix_quality_test_runs_commit", "test_runs", ["workflow_run_id", "commit_sha"], schema=QUALITY_SCHEMA
    )

    op.create_table(
        "evidence_bundles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "test_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                f"{QUALITY_SCHEMA}.test_runs.id",
                name="fk_evidence_bundles_test_run",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("bundle_hash", sa.String(71), nullable=False),
        sa.Column("bundle", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("test_run_id", name="uq_evidence_bundles_test_run"),
        schema=QUALITY_SCHEMA,
    )
    op.create_index(
        "ix_evidence_bundles_workflow",
        "evidence_bundles",
        ["workflow_run_id", "commit_sha"],
        schema=QUALITY_SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("evidence_bundles", schema=QUALITY_SCHEMA)
    op.drop_table("test_runs", schema=QUALITY_SCHEMA)
    op.drop_table("workspace_commits", schema=CODE_SCHEMA)
    op.drop_table("repository_workspaces", schema=CODE_SCHEMA)
    op.drop_table("registered_repositories", schema=CODE_SCHEMA)
    op.execute(f"DROP SCHEMA IF EXISTS {QUALITY_SCHEMA}")
    op.execute(f"DROP SCHEMA IF EXISTS {CODE_SCHEMA}")
