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

SCHEMA = "specification"

metadata = MetaData(schema=SCHEMA)

scopes = Table(
    "scopes",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("project_key", String(128), nullable=False),
    Column("change_key", String(128), nullable=False),
    Column("profile_key", String(128), nullable=False),
    Column("profile_version", Integer, nullable=False),
    Column("status", String(16), nullable=False),
    Column("trace_revision", Integer, nullable=False, default=0),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("project_key", "change_key", name="uq_scopes_project_change"),
    CheckConstraint("profile_version > 0", name="ck_scopes_profile_version_positive"),
)

artifact_type_definitions = Table(
    "artifact_type_definitions",
    metadata,
    Column("artifact_type", String(64), nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("schema_json", Text, nullable=False),
    Column("allowed_producer_roles", JSONB, nullable=False),
    Column("default_approval_mode", String(32), nullable=False),
    Column("required_upstream_types", JSONB, nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("artifact_type", "schema_version", name="uq_type_definitions_type_schema"),
)

artifact_profiles = Table(
    "artifact_profiles",
    metadata,
    Column("profile_key", String(128), nullable=False),
    Column("version", Integer, nullable=False),
    Column("required_types", JSONB, nullable=False),
    Column("optional_types", JSONB, nullable=False),
    Column("required_upstream", JSONB, nullable=False),
    Column("approval_overrides", JSONB, nullable=False),
    Column("semantic_review_required", Boolean, nullable=False),
    Column("require_evidence", Boolean, nullable=False),
    Column("rule_set_key", String(128), nullable=False),
    Column("rule_set_version", Integer, nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("profile_key", "version", name="uq_profiles_key_version"),
)

validation_rule_sets = Table(
    "validation_rule_sets",
    metadata,
    Column("rule_set_key", String(128), nullable=False),
    Column("version", Integer, nullable=False),
    Column("rules", JSONB, nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("rule_set_key", "version", name="uq_rule_sets_key_version"),
)

artifacts = Table(
    "artifacts",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "scope_id", Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.scopes.id", name="fk_artifacts_scope"), nullable=False
    ),
    Column("artifact_type", String(64), nullable=False),
    Column("revision", Integer, nullable=False),
    Column("current_approved_version_id", Uuid(as_uuid=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    CheckConstraint("revision > 0", name="ck_artifacts_revision_positive"),
    Index("ix_artifacts_scope_type", "scope_id", "artifact_type"),
)

artifact_versions = Table(
    "artifact_versions",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "artifact_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.artifacts.id", name="fk_versions_artifact"),
        nullable=False,
    ),
    Column("version_number", Integer, nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("content_hash", String(71), nullable=False),
    Column("content_ref", String(255), nullable=False),
    Column("provenance", JSONB, nullable=False),
    Column("status", String(24), nullable=False),
    Column("freshness", String(16), nullable=False),
    Column("supersedes_version_id", Uuid(as_uuid=True), nullable=True),
    Column("upstream_refs", JSONB, nullable=False),
    Column("latest_validation_report_id", Uuid(as_uuid=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("validated_at", DateTime(timezone=True), nullable=True),
    Column("approved_at", DateTime(timezone=True), nullable=True),
    Column("superseded_at", DateTime(timezone=True), nullable=True),
    Column("stale_since", DateTime(timezone=True), nullable=True),
    Column("stale_reason", String(500), nullable=True),
    Column("stale_upstream_ref", JSONB, nullable=True),
    UniqueConstraint("artifact_id", "version_number", name="uq_versions_artifact_number"),
    UniqueConstraint("artifact_id", "content_hash", name="uq_versions_artifact_hash"),
    CheckConstraint("version_number > 0", name="ck_versions_number_positive"),
    CheckConstraint("schema_version > 0", name="ck_versions_schema_positive"),
)

approval_bindings = Table(
    "approval_bindings",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column(
        "artifact_version_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.artifact_versions.id", name="fk_bindings_version", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("approval_ref", String(128), nullable=False),
    Column("mode", String(32), nullable=False),
    Column("decision", String(32), nullable=False),
    Column("approver_id", String(128), nullable=True),
    Column("content_hash", String(71), nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("decided_at", DateTime(timezone=True), nullable=False),
    Column("expires_at", DateTime(timezone=True), nullable=True),
    Column("status", String(24), nullable=False),
    Column("invalidated_at", DateTime(timezone=True), nullable=True),
    Column("reason", String(500), nullable=True),
    Index("ix_bindings_version", "artifact_version_id"),
)

validation_reports = Table(
    "validation_reports",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("artifact_id", Uuid(as_uuid=True), nullable=False),
    Column("artifact_version_id", Uuid(as_uuid=True), nullable=False),
    Column("target_ref", JSONB, nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("rule_set_version", String(128), nullable=False),
    Column("profile_version", String(128), nullable=False),
    Column("outcome", String(32), nullable=False),
    Column("deterministic_findings", JSONB, nullable=False),
    Column("semantic_advisory", JSONB, nullable=True),
    Column("engine_version", String(128), nullable=False),
    Column("input_hashes", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Index("ix_validation_reports_version", "artifact_version_id"),
)

validation_findings = Table(
    "validation_findings",
    metadata,
    Column(
        "report_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.validation_reports.id", name="fk_findings_report"),
        primary_key=True,
    ),
    Column("position", Integer, primary_key=True),
    Column("code", String(100), nullable=False),
    Column("severity", String(24), nullable=False),
    Column("path", String(500), nullable=False),
    Column("message", String(1000), nullable=False),
    Column("blocking", Boolean, nullable=False),
)

external_references = Table(
    "external_references",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "scope_id", Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.scopes.id", name="fk_external_refs_scope"), nullable=False
    ),
    Column("kind", String(32), nullable=False),
    Column("external_id", String(200), nullable=False),
    Column("external_version", String(200), nullable=False),
    Column("content_hash", String(71), nullable=False),
    Column("source_context", String(100), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("scope_id", "kind", "external_id", "external_version", name="uq_external_refs_key"),
)

trace_links = Table(
    "trace_links",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "scope_id", Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.scopes.id", name="fk_trace_links_scope"), nullable=False
    ),
    Column("from_node", JSONB, nullable=False),
    Column("to_node", JSONB, nullable=False),
    Column("relation", String(32), nullable=False),
    Column("status", String(16), nullable=False),
    Column("created_by", String(128), nullable=False),
    Column("idempotency_key", String(128), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("retracted_at", DateTime(timezone=True), nullable=True),
    Column("retraction_reason", String(500), nullable=True),
    UniqueConstraint("scope_id", "idempotency_key", name="uq_trace_links_scope_idempotency"),
    Index("ix_trace_links_scope", "scope_id"),
)

trace_elements = Table(
    "trace_elements",
    metadata,
    Column(
        "artifact_version_id",
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.artifact_versions.id", name="fk_trace_elements_version", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("element_kind", String(32), primary_key=True),
    Column("element_key", String(128), primary_key=True),
)

sdd_commands = Table(
    "sdd_commands",
    metadata,
    Column("idempotency_key", String(128), primary_key=True),
    Column("command_type", String(100), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("payload_hash", String(71), nullable=False),
    Column("result", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

sdd_events = Table(
    "sdd_events",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("aggregate_type", String(100), nullable=False),
    Column("aggregate_id", Uuid(as_uuid=True), nullable=False),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", String(20), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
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
    Index("ix_outbox_events_unpublished", "published_at"),
)

audit_log = Table(
    "audit_log",
    metadata,
    Column("sequence", BigInteger, primary_key=True, autoincrement=True),
    Column("id", Uuid(as_uuid=True), nullable=False, unique=True),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("action", String(100), nullable=False),
    Column("subject", String(200), nullable=False),
    Column("outcome", String(64), nullable=False),
    Column("details", JSONB, nullable=False),
    Column("previous_hash", String(128), nullable=False),
    Column("entry_hash", String(128), nullable=False, unique=True),
)
