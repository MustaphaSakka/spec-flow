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
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA = "code_repository"

metadata = MetaData(schema=SCHEMA)

registered_repositories = Table(
    "registered_repositories",
    metadata,
    Column("repository_id", BigInteger, primary_key=True),
    Column("full_name", String(200), nullable=False),
    Column("clone_source", String(1000), nullable=False),
    Column("default_branch", String(200), nullable=False),
    Column("active", Boolean, nullable=False, default=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("repository_id > 0", name="ck_registered_repositories_id_positive"),
    UniqueConstraint("full_name", name="uq_registered_repositories_full_name"),
)

repository_workspaces = Table(
    "repository_workspaces",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("workflow_run_id", Uuid(as_uuid=True), nullable=False),
    Column("repository_id", BigInteger, nullable=False),
    Column("repository_full_name", String(200), nullable=False),
    Column("base_branch", String(200), nullable=False),
    Column("base_commit_sha", String(64), nullable=True),
    Column("branch_name", String(200), nullable=False),
    Column("workspace_ref", String(64), nullable=False),
    Column("status", String(24), nullable=False),
    Column("head_commit_sha", String(64), nullable=True),
    Column("revision", Integer, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("ready_at", DateTime(timezone=True), nullable=True),
    Column("completed_at", DateTime(timezone=True), nullable=True),
    Column("cleanup_requested_at", DateTime(timezone=True), nullable=True),
    Column("cleaned_at", DateTime(timezone=True), nullable=True),
    Column("failure_code", String(100), nullable=True),
    UniqueConstraint("workflow_run_id", name="uq_repository_workspaces_workflow"),
    UniqueConstraint("branch_name", name="uq_repository_workspaces_branch"),
    UniqueConstraint("workspace_ref", name="uq_repository_workspaces_ref"),
    CheckConstraint(
        "status IN ('CREATING', 'READY', 'ACTIVE', 'COMPLETED', 'FAILED', 'CLEANUP_PENDING', 'CLEANED')",
        name="ck_repository_workspaces_status",
    ),
    CheckConstraint("revision > 0", name="ck_repository_workspaces_revision_positive"),
    Index("ix_repository_workspaces_status", "status"),
)

workspace_commits = Table(
    "workspace_commits",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "workspace_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.repository_workspaces.id", name="fk_workspace_commits_workspace", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("workflow_run_id", Uuid(as_uuid=True), nullable=False),
    Column("branch_name", String(200), nullable=False),
    Column("commit_sha", String(64), nullable=False),
    Column("parent_commit_sha", String(64), nullable=False),
    Column("message", Text, nullable=False),
    Column("task_keys", JSONB, nullable=False),
    Column("agent_role", String(100), nullable=False),
    Column("files_changed", JSONB, nullable=False),
    Column("change_hash", String(71), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("workspace_id", "idempotency_key", name="uq_workspace_commits_idempotency"),
    UniqueConstraint("workspace_id", "commit_sha", name="uq_workspace_commits_sha"),
    Index("ix_workspace_commits_workflow", "workflow_run_id"),
)
