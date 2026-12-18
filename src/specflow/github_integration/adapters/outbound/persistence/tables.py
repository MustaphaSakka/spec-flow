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
)
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA = "github_integration"

metadata = MetaData(schema=SCHEMA)

registered_repositories = Table(
    "registered_repositories",
    metadata,
    Column("repository_id", BigInteger, primary_key=True),
    Column("installation_id", BigInteger, nullable=False),
    Column("full_name", String(200), nullable=False),
    Column("default_branch", String(255), nullable=False),
    Column("activation_label", String(100), nullable=False),
    Column("active", Boolean, nullable=False, default=True),
    Column("policy_version", String(50), nullable=False),
    Column("push_remote_url", String(1000), nullable=True),
    Column("pr_enabled", Boolean, nullable=False, server_default=sa_text("true")),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("repository_id > 0", name="ck_registered_repositories_repository_id_positive"),
    CheckConstraint("installation_id > 0", name="ck_registered_repositories_installation_id_positive"),
    UniqueConstraint("full_name", name="uq_registered_repositories_full_name"),
)

issue_intakes = Table(
    "issue_intakes",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "repository_id",
        BigInteger,
        ForeignKey(f"{SCHEMA}.registered_repositories.repository_id", name="fk_issue_intakes_repository"),
        nullable=False,
    ),
    Column("issue_number", Integer, nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("issue_snapshot", JSONB, nullable=False),
    Column("activation_label", String(100), nullable=False),
    Column("policy_version", String(50), nullable=False),
    Column("source_delivery_id", String(128), nullable=False),
    Column("status", String(40), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("issue_number > 0", name="ck_issue_intakes_issue_number_positive"),
    UniqueConstraint("repository_id", "issue_number", name="uq_issue_intakes_repository_issue"),
    UniqueConstraint("idempotency_key", name="uq_issue_intakes_idempotency_key"),
    UniqueConstraint("source_delivery_id", name="uq_issue_intakes_source_delivery_id"),
)

webhook_deliveries = Table(
    "webhook_deliveries",
    metadata,
    Column("delivery_id", String(128), primary_key=True),
    Column("event_type", String(64), nullable=False),
    Column("action", String(100), nullable=True),
    Column("repository_id", BigInteger, nullable=True),
    Column("installation_id", BigInteger, nullable=True),
    Column("payload_hash", String(71), nullable=False),
    Column("outcome", String(40), nullable=False),
    Column("reason_code", String(64), nullable=True),
    Column(
        "intake_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.issue_intakes.id", name="fk_webhook_deliveries_intake"),
        nullable=True,
    ),
    Column("received_at", DateTime(timezone=True), nullable=False),
    Column("processed_at", DateTime(timezone=True), nullable=True),
    Column("correlation_id", String(128), nullable=True),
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
    UniqueConstraint("aggregate_type", "aggregate_id", "event_type", name="uq_outbox_events_aggregate_event"),
)


pull_requests = Table(
    "pull_requests",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("workflow_run_id", Uuid(as_uuid=True), nullable=False),
    Column("workflow_step_id", Uuid(as_uuid=True), nullable=True),
    Column("repository_id", BigInteger, nullable=False),
    Column("repository_full_name", String(200), nullable=False),
    Column("installation_id", BigInteger, nullable=False),
    Column("source_branch", String(255), nullable=False),
    Column("base_branch", String(255), nullable=False),
    Column("commit_sha", String(64), nullable=False),
    Column("title", String(256), nullable=False),
    Column("body_hash", String(71), nullable=False),
    Column("proposal_hash", String(71), nullable=False),
    Column("state", String(24), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("github_pr_id", BigInteger, nullable=True),
    Column("github_pr_number", Integer, nullable=True),
    Column("github_url", String(500), nullable=True),
    Column("attempts", Integer, nullable=False),
    Column("last_error_code", String(100), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("reconciled_at", DateTime(timezone=True), nullable=True),
    CheckConstraint("repository_id > 0", name="ck_github_pull_requests_repository_id_positive"),
    CheckConstraint("installation_id > 0", name="ck_github_pull_requests_installation_id_positive"),
    CheckConstraint("attempts >= 0", name="ck_github_pull_requests_attempts_non_negative"),
    CheckConstraint("state IN ('PENDING', 'OPEN', 'CLOSED')", name="ck_github_pull_requests_state"),
    CheckConstraint("commit_sha ~ '^[0-9a-f]{40}([0-9a-f]{24})?$'", name="ck_github_pull_requests_commit_sha"),
    CheckConstraint("body_hash ~ '^sha256:[0-9a-f]{64}$'", name="ck_github_pull_requests_body_hash"),
    CheckConstraint("proposal_hash ~ '^sha256:[0-9a-f]{64}$'", name="ck_github_pull_requests_proposal_hash"),
    CheckConstraint(
        "(state = 'OPEN' AND github_pr_id IS NOT NULL AND github_pr_number IS NOT NULL "
        "AND github_url IS NOT NULL) OR (state <> 'OPEN')",
        name="ck_github_pull_requests_open_fields",
    ),
    UniqueConstraint("idempotency_key", name="uq_github_pull_requests_idempotency"),
    UniqueConstraint(
        "repository_full_name",
        "source_branch",
        "base_branch",
        "commit_sha",
        name="uq_github_pull_requests_natural_key",
    ),
    UniqueConstraint("repository_full_name", "github_pr_number", name="uq_github_pull_requests_repo_number"),
    Index("ix_github_pull_requests_workflow", "workflow_run_id"),
)

pull_request_events = Table(
    "pull_request_events",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("workflow_run_id", Uuid(as_uuid=True), nullable=False),
    Column(
        "pull_request_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.pull_requests.id", name="fk_github_pull_request_events_request", ondelete="RESTRICT"),
        nullable=True,
    ),
    Column("event_type", String(64), nullable=False),
    Column("details", JSONB, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Index("ix_github_pull_request_events_workflow", "workflow_run_id"),
)
