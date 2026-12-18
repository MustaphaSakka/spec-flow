from __future__ import annotations

from sqlalchemy import (
    BigInteger,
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

SCHEMA = "approval"

metadata = MetaData(schema=SCHEMA)

approval_requests = Table(
    "approval_requests",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("workflow_run_id", Uuid(as_uuid=True), nullable=False),
    Column("workflow_step_id", Uuid(as_uuid=True), nullable=True),
    Column("workflow_step_name", String(64), nullable=False),
    Column("gate_type", String(16), nullable=False),
    Column("status", String(16), nullable=False),
    Column("scope_id", Uuid(as_uuid=True), nullable=True),
    Column("artifact_id", Uuid(as_uuid=True), nullable=True),
    Column("artifact_type", String(64), nullable=True),
    Column("artifact_version", Integer, nullable=True),
    Column("artifact_version_id", Uuid(as_uuid=True), nullable=True),
    Column("content_hash", String(71), nullable=True),
    Column("schema_version", Integer, nullable=True),
    Column("correlation_id", String(128), nullable=False),
    Column("requested_by", String(128), nullable=False),
    Column("policy_version", String(64), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("request_hash", String(71), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=True),
    Column("proposal_repository_full_name", String(200), nullable=True),
    Column("proposal_source_branch", String(255), nullable=True),
    Column("proposal_base_branch", String(255), nullable=True),
    Column("proposal_commit_sha", String(64), nullable=True),
    Column("proposal_title", String(256), nullable=True),
    Column("proposal_body", Text, nullable=True),
    Column("proposal", JSONB(none_as_null=True), nullable=True),
    Column("proposal_hash", String(71), nullable=True),
    UniqueConstraint("idempotency_key", name="uq_approval_requests_idempotency_key"),
    CheckConstraint("gate_type IN ('SPEC', 'PLAN', 'PR')", name="ck_approval_requests_gate_type"),
    CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED')", name="ck_approval_requests_status"),
    CheckConstraint(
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
        name="ck_approval_requests_target_shape",
    ),
    CheckConstraint(
        "(status = 'PENDING' AND decided_at IS NULL) "
        "OR (status IN ('APPROVED', 'REJECTED') AND decided_at IS NOT NULL)",
        name="ck_approval_requests_decided_shape",
    ),
    Index("ix_approval_requests_status_created", "status", "created_at"),
    Index("ix_approval_requests_workflow", "workflow_run_id"),
)

approval_decisions = Table(
    "approval_decisions",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "request_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.approval_requests.id", name="fk_approval_decisions_request", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("operator_id", String(128), nullable=False),
    Column("operator_roles", JSONB, nullable=False),
    Column("decision", String(16), nullable=False),
    Column("comment", Text, nullable=True),
    Column("decided_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("request_id", name="uq_approval_decisions_request"),
    CheckConstraint("decision IN ('APPROVED', 'REJECTED')", name="ck_approval_decisions_decision"),
    CheckConstraint("operator_id <> 'simulated-approver'", name="ck_approval_decisions_real_operator"),
    CheckConstraint("length(btrim(operator_id)) > 0", name="ck_approval_decisions_operator_not_blank"),
)

approval_history = Table(
    "approval_history",
    metadata,
    Column("sequence", BigInteger, primary_key=True, autoincrement=True),
    Column("id", Uuid(as_uuid=True), nullable=False, unique=True),
    Column(
        "request_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.approval_requests.id", name="fk_approval_history_request", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("actor_kind", String(16), nullable=False),
    Column("action", String(64), nullable=False),
    Column("status_from", String(16), nullable=True),
    Column("status_to", String(16), nullable=True),
    Column("details", JSONB, nullable=False),
    Index("ix_approval_history_request", "request_id", "sequence"),
)

approval_commands = Table(
    "approval_commands",
    metadata,
    Column("idempotency_key", String(200), primary_key=True),
    Column("command_type", String(64), nullable=False),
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
    Index("ix_approval_outbox_unpublished", "published_at"),
)
