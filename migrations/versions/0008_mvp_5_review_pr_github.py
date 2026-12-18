"""MVP-5 — Review/PR réels, approbation liée et livraison GitHub contrôlée.

Revision ID: 0008_mvp_5_review_pr_github
Revises: 0007_mvp_4_code_quality
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_mvp_5_review_pr_github"
down_revision: str | Sequence[str] | None = "0007_mvp_4_code_quality"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

GITHUB_SCHEMA = "github_integration"
APPROVAL_SCHEMA = "approval"
QUALITY_SCHEMA = "quality_review"


def upgrade() -> None:
    # github_integration — configuration sortante et persistance idempotente des PR
    op.add_column(
        "registered_repositories",
        sa.Column("push_remote_url", sa.String(1000), nullable=True),
        schema=GITHUB_SCHEMA,
    )
    op.add_column(
        "registered_repositories",
        sa.Column(
            "pr_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        schema=GITHUB_SCHEMA,
    )

    op.create_table(
        "pull_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workflow_step_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("repository_id", sa.BigInteger(), nullable=False),
        sa.Column("repository_full_name", sa.String(200), nullable=False),
        sa.Column("installation_id", sa.BigInteger(), nullable=False),
        sa.Column("source_branch", sa.String(255), nullable=False),
        sa.Column("base_branch", sa.String(255), nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("body_hash", sa.String(71), nullable=False),
        sa.Column("proposal_hash", sa.String(71), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("github_pr_id", sa.BigInteger(), nullable=True),
        sa.Column("github_pr_number", sa.Integer(), nullable=True),
        sa.Column("github_url", sa.String(500), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("last_error_code", sa.String(100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("repository_id > 0", name="ck_github_pull_requests_repository_id_positive"),
        sa.CheckConstraint("installation_id > 0", name="ck_github_pull_requests_installation_id_positive"),
        sa.CheckConstraint("attempts >= 0", name="ck_github_pull_requests_attempts_non_negative"),
        sa.CheckConstraint("state IN ('PENDING', 'OPEN', 'CLOSED')", name="ck_github_pull_requests_state"),
        sa.CheckConstraint("commit_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'", name="ck_github_pull_requests_commit_sha"),
        sa.CheckConstraint("body_hash ~ '^sha256:[0-9a-f]{64}$'", name="ck_github_pull_requests_body_hash"),
        sa.CheckConstraint("proposal_hash ~ '^sha256:[0-9a-f]{64}$'", name="ck_github_pull_requests_proposal_hash"),
        sa.CheckConstraint(
            "(state = 'OPEN' AND github_pr_id IS NOT NULL AND github_pr_number IS NOT NULL "
            "AND github_url IS NOT NULL) OR (state <> 'OPEN')",
            name="ck_github_pull_requests_open_fields",
        ),
        sa.UniqueConstraint("idempotency_key", name="uq_github_pull_requests_idempotency"),
        sa.UniqueConstraint(
            "repository_full_name",
            "source_branch",
            "base_branch",
            "commit_sha",
            name="uq_github_pull_requests_natural_key",
        ),
        sa.UniqueConstraint("repository_full_name", "github_pr_number", name="uq_github_pull_requests_repo_number"),
        schema=GITHUB_SCHEMA,
    )
    op.create_index(
        "ix_github_pull_requests_workflow",
        "pull_requests",
        ["workflow_run_id"],
        schema=GITHUB_SCHEMA,
    )

    op.create_table(
        "pull_request_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "pull_request_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                f"{GITHUB_SCHEMA}.pull_requests.id",
                name="fk_github_pull_request_events_request",
                ondelete="RESTRICT",
            ),
            nullable=True,
        ),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        schema=GITHUB_SCHEMA,
    )
    op.create_index(
        "ix_github_pull_request_events_workflow",
        "pull_request_events",
        ["workflow_run_id"],
        schema=GITHUB_SCHEMA,
    )

    # approval — liaison immuable de l'approbation PR à la proposition exacte
    op.add_column(
        "approval_requests",
        sa.Column("proposal_repository_full_name", sa.String(200), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.add_column(
        "approval_requests",
        sa.Column("proposal_source_branch", sa.String(255), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.add_column(
        "approval_requests",
        sa.Column("proposal_base_branch", sa.String(255), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.add_column(
        "approval_requests",
        sa.Column("proposal_commit_sha", sa.String(64), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.add_column(
        "approval_requests",
        sa.Column("proposal_title", sa.String(256), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.add_column(
        "approval_requests",
        sa.Column("proposal_body", sa.Text(), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.add_column(
        "approval_requests",
        sa.Column("proposal", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.add_column(
        "approval_requests",
        sa.Column("proposal_hash", sa.String(71), nullable=True),
        schema=APPROVAL_SCHEMA,
    )
    op.drop_constraint(
        "ck_approval_requests_target_shape",
        "approval_requests",
        schema=APPROVAL_SCHEMA,
        type_="check",
    )
    op.create_check_constraint(
        "ck_approval_requests_target_shape",
        "approval_requests",
        "(gate_type = 'PR' AND scope_id IS NULL AND artifact_id IS NULL AND artifact_type IS NULL "
        "AND artifact_version IS NULL AND artifact_version_id IS NULL AND content_hash IS NULL "
        "AND schema_version IS NULL AND ("
        "(proposal_hash IS NULL AND proposal IS NULL AND proposal_repository_full_name IS NULL "
        "AND proposal_source_branch IS NULL AND proposal_base_branch IS NULL "
        "AND proposal_commit_sha IS NULL AND proposal_title IS NULL AND proposal_body IS NULL) OR "
        "(proposal_hash ~ '^sha256:[0-9a-f]{64}$' AND proposal IS NOT NULL "
        "AND proposal_repository_full_name IS NOT NULL AND proposal_source_branch IS NOT NULL "
        "AND proposal_base_branch IS NOT NULL "
        "AND proposal_commit_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$' "
        "AND proposal_title IS NOT NULL AND length(btrim(proposal_title)) > 0 "
        "AND proposal_body IS NOT NULL AND length(btrim(proposal_body)) > 0))) OR "
        "(gate_type IN ('SPEC', 'PLAN') AND scope_id IS NOT NULL AND artifact_id IS NOT NULL "
        "AND artifact_type = CASE gate_type WHEN 'SPEC' THEN 'FUNCTIONAL_SPECIFICATION' "
        "ELSE 'IMPLEMENTATION_PLAN' END AND artifact_version > 0 AND artifact_version_id IS NOT NULL "
        "AND content_hash IS NOT NULL AND content_hash ~ '^sha256:[0-9a-f]{64}$' AND schema_version > 0 "
        "AND proposal_hash IS NULL AND proposal IS NULL AND proposal_repository_full_name IS NULL "
        "AND proposal_source_branch IS NULL AND proposal_base_branch IS NULL "
        "AND proposal_commit_sha IS NULL AND proposal_title IS NULL AND proposal_body IS NULL)",
        schema=APPROVAL_SCHEMA,
    )

    # quality_review — rapports de revue persistants et liés aux preuves/commit
    op.create_table(
        "review_reports",
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False, unique=True),
        sa.Column("workflow_run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("workflow_step_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("reviewed_commit_sha", sa.String(64), nullable=False),
        sa.Column("findings", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("evidence_refs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("proposal", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("proposal_hash", sa.String(71), nullable=True),
        sa.Column("invocation", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("attempt > 0", name="ck_quality_review_reports_attempt_positive"),
        sa.CheckConstraint(
            "status IN ('APPROVED', 'CHANGES_REQUESTED', 'BLOCKED', 'ERROR')",
            name="ck_quality_review_reports_status",
        ),
        sa.CheckConstraint(
            "reviewed_commit_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'",
            name="ck_quality_review_reports_commit_sha",
        ),
        sa.CheckConstraint(
            "proposal_hash IS NULL OR proposal_hash ~ '^sha256:[0-9a-f]{64}$'",
            name="ck_quality_review_reports_proposal_hash",
        ),
        sa.UniqueConstraint("workflow_run_id", "workflow_step_id", "attempt", name="uq_quality_review_reports_attempt"),
        schema=QUALITY_SCHEMA,
    )
    op.create_index(
        "ix_quality_review_reports_workflow",
        "review_reports",
        ["workflow_run_id", "reviewed_commit_sha"],
        schema=QUALITY_SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_quality_review_reports_workflow", table_name="review_reports", schema=QUALITY_SCHEMA)
    op.drop_table("review_reports", schema=QUALITY_SCHEMA)

    op.drop_constraint(
        "ck_approval_requests_target_shape",
        "approval_requests",
        schema=APPROVAL_SCHEMA,
        type_="check",
    )
    for column in (
        "proposal_hash",
        "proposal",
        "proposal_body",
        "proposal_title",
        "proposal_commit_sha",
        "proposal_base_branch",
        "proposal_source_branch",
        "proposal_repository_full_name",
    ):
        op.drop_column("approval_requests", column, schema=APPROVAL_SCHEMA)
    op.create_check_constraint(
        "ck_approval_requests_target_shape",
        "approval_requests",
        "(gate_type = 'PR' AND scope_id IS NULL AND artifact_id IS NULL AND artifact_type IS NULL "
        "AND artifact_version IS NULL AND artifact_version_id IS NULL AND content_hash IS NULL "
        "AND schema_version IS NULL) OR (gate_type IN ('SPEC', 'PLAN') AND scope_id IS NOT NULL "
        "AND artifact_id IS NOT NULL AND artifact_type = CASE gate_type WHEN 'SPEC' "
        "THEN 'FUNCTIONAL_SPECIFICATION' ELSE 'IMPLEMENTATION_PLAN' END AND artifact_version > 0 "
        "AND artifact_version_id IS NOT NULL AND content_hash IS NOT NULL "
        "AND content_hash ~ '^sha256:[0-9a-f]{64}$' AND schema_version > 0)",
        schema=APPROVAL_SCHEMA,
    )

    op.drop_index(
        "ix_github_pull_request_events_workflow",
        table_name="pull_request_events",
        schema=GITHUB_SCHEMA,
    )
    op.drop_table("pull_request_events", schema=GITHUB_SCHEMA)
    op.drop_index("ix_github_pull_requests_workflow", table_name="pull_requests", schema=GITHUB_SCHEMA)
    op.drop_table("pull_requests", schema=GITHUB_SCHEMA)
    op.drop_column("registered_repositories", "pr_enabled", schema=GITHUB_SCHEMA)
    op.drop_column("registered_repositories", "push_remote_url", schema=GITHUB_SCHEMA)
