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

SCHEMA = "quality_review"

metadata = MetaData(schema=SCHEMA)

test_runs = Table(
    "test_runs",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("workflow_run_id", Uuid(as_uuid=True), nullable=False),
    Column("workspace_id", Uuid(as_uuid=True), nullable=False),
    Column("commit_sha", String(64), nullable=False),
    Column("command_id", String(64), nullable=False),
    Column("outcome", String(16), nullable=False),
    Column("exit_code", Integer, nullable=True),
    Column("duration_ms", BigInteger, nullable=False),
    Column("tests_total", Integer, nullable=True),
    Column("tests_passed", Integer, nullable=True),
    Column("tests_failed", Integer, nullable=True),
    Column("tests_skipped", Integer, nullable=True),
    Column("summary", Text, nullable=False),
    Column("stdout_excerpt", Text, nullable=False),
    Column("stderr_excerpt", Text, nullable=False),
    Column("error_code", String(100), nullable=True),
    Column("evidence_bundle_id", Uuid(as_uuid=True), nullable=False),
    Column("test_external_id", String(200), nullable=False),
    Column("test_content_hash", String(71), nullable=False),
    Column("evidence_external_id", String(200), nullable=False),
    Column("evidence_content_hash", String(71), nullable=False),
    Column("policy_version", String(100), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("result_payload", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("idempotency_key", name="uq_quality_test_runs_idempotency"),
    CheckConstraint("outcome IN ('PASS', 'FAIL', 'BLOCKED', 'ERROR')", name="ck_quality_test_runs_outcome"),
    Index("ix_quality_test_runs_workflow", "workflow_run_id"),
    Index("ix_quality_test_runs_commit", "workflow_run_id", "commit_sha"),
)

evidence_bundles = Table(
    "evidence_bundles",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "test_run_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.test_runs.id", name="fk_evidence_bundles_test_run", ondelete="RESTRICT"),
        nullable=False,
    ),
    Column("workflow_run_id", Uuid(as_uuid=True), nullable=False),
    Column("commit_sha", String(64), nullable=False),
    Column("bundle_hash", String(71), nullable=False),
    Column("bundle", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("test_run_id", name="uq_evidence_bundles_test_run"),
    Index("ix_evidence_bundles_workflow", "workflow_run_id", "commit_sha"),
)
