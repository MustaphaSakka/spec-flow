from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB

SCHEMA = "eventing"

metadata = MetaData(schema=SCHEMA)

inbox_messages = Table(
    "inbox_messages",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("consumer_name", String(128), nullable=False),
    Column("source_module", String(64), nullable=False),
    Column("source_event_id", Uuid(as_uuid=True), nullable=False),
    Column("envelope_version", String(8), nullable=False),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", String(20), nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("aggregate_type", String(100), nullable=False),
    Column("aggregate_id", Uuid(as_uuid=True), nullable=False),
    Column("idempotency_key", String(200), nullable=False),
    Column("correlation_id", String(128), nullable=False),
    Column("causation_id", String(128), nullable=True),
    Column("payload", JSONB, nullable=False),
    Column("payload_hash", String(71), nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False),
    Column("status", String(24), nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("max_attempts", Integer, nullable=False),
    Column("next_attempt_at", DateTime(timezone=True), nullable=False),
    Column("lease_owner", String(128), nullable=True),
    Column("lease_epoch", Integer, nullable=False, default=0),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("last_error_code", String(100), nullable=True),
    Column("last_error_at", DateTime(timezone=True), nullable=True),
    Column("processed_at", DateTime(timezone=True), nullable=True),
    UniqueConstraint("consumer_name", "source_module", "source_event_id", name="uq_inbox_consumer_event"),
    Index("ix_inbox_claim", "consumer_name", "status", "next_attempt_at"),
    Index("ix_inbox_lease_expiry", "status", "lease_expires_at"),
)

dead_letters = Table(
    "dead_letters",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("inbox_message_id", Uuid(as_uuid=True), nullable=False),
    Column("consumer_name", String(128), nullable=False),
    Column("source_module", String(64), nullable=False),
    Column("source_event_id", Uuid(as_uuid=True), nullable=False),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", String(20), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("failure_code", String(100), nullable=False),
    Column("failure_message", String(500), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("failed_at", DateTime(timezone=True), nullable=False),
    Column("replayed_at", DateTime(timezone=True), nullable=True),
    Column("replay_count", Integer, nullable=False, default=0),
    Index("ix_dead_letters_unresolved", "replayed_at"),
)

relay_attempts = Table(
    "relay_attempts",
    metadata,
    Column("source_module", String(64), primary_key=True),
    Column("event_id", Uuid(as_uuid=True), primary_key=True),
    Column("attempts", Integer, nullable=False, default=0),
    Column("next_attempt_at", DateTime(timezone=True), nullable=False),
    Column("last_error_code", String(100), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

subscriptions = Table(
    "subscriptions",
    metadata,
    Column("consumer_name", String(128), primary_key=True),
    Column("source_module", String(64), primary_key=True),
    Column("event_type", String(100), primary_key=True),
    Column("schema_version", String(20), nullable=True),
    Column("active", Boolean, nullable=False, default=True),
    Column("max_attempts", Integer, nullable=False, default=5),
)

replay_commands = Table(
    "replay_commands",
    metadata,
    Column("idempotency_key", String(128), primary_key=True),
    Column("dead_letter_id", Uuid(as_uuid=True), nullable=False),
    Column("actor_id", String(128), nullable=False),
    Column("result", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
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
    Column("details", JSONB, nullable=False),
)
