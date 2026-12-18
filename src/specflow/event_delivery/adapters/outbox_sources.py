from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Column,
    Connection,
    DateTime,
    Engine,
    Integer,
    MetaData,
    String,
    Table,
    Uuid,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB

from ..application.contracts import ENVELOPE_VERSION, EventEnvelope
from .persistence.tables import relay_attempts

# Définitions minimales des tables d'outbox productrices (lecture/écriture publiées par leurs contrats).
M1_OUTBOX = Table(
    "outbox_events",
    MetaData(schema="github_integration"),
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("aggregate_type", String(100), nullable=False),
    Column("aggregate_id", Uuid(as_uuid=True), nullable=False),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", String(20), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=True),
    Column("attempts", Integer, nullable=False, server_default="0"),
)

M2_OUTBOX = Table(
    "outbox_events",
    MetaData(schema="specification"),
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("aggregate_type", String(100), nullable=False),
    Column("aggregate_id", Uuid(as_uuid=True), nullable=False),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", String(20), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=True),
    Column("attempts", Integer, nullable=False, server_default="0"),
)


M3_APPROVAL_OUTBOX = Table(
    "outbox_events",
    MetaData(schema="approval"),
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("aggregate_type", String(100), nullable=False),
    Column("aggregate_id", Uuid(as_uuid=True), nullable=False),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", String(20), nullable=False),
    Column("payload", JSONB, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=True),
    Column("attempts", Integer, nullable=False, server_default="0"),
)


class SqlAlchemyOutboxSource:
    """Adaptateur OutboxSourcePort lié à la connexion du relais (aucun commit autonome)."""

    def __init__(
        self,
        *,
        connection: Connection,
        table: Table,
        source_module: str,
        correlation_keys: tuple[str, ...],
        idempotency_keys: tuple[str, ...],
    ) -> None:
        self._conn = connection
        self._table = table
        self.source_module = source_module
        self._correlation_keys = correlation_keys
        self._idempotency_keys = idempotency_keys

    def claim_one_unpublished(self, now: datetime, *, max_attempts: int | None = None) -> EventEnvelope | None:
        backoff_conditions = [relay_attempts.c.next_attempt_at > now]
        if max_attempts is not None:
            backoff_conditions.append(relay_attempts.c.attempts >= max_attempts)
        excluded = (
            select(relay_attempts.c.event_id)
            .where(
                relay_attempts.c.source_module == self.source_module,
                relay_attempts.c.event_id == self._table.c.id,
                or_(*backoff_conditions),
            )
            .exists()
        )
        statement = (
            select(self._table)
            .where(self._table.c.published_at.is_(None), ~excluded)
            .order_by(self._table.c.occurred_at, self._table.c.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        row = self._conn.execute(statement).mappings().first()
        if row is None:
            return None
        payload_raw = row["payload"]
        payload: dict[str, Any] = dict(payload_raw) if isinstance(payload_raw, dict) else {}
        event_id = UUID(str(row["id"]))
        correlation_id = self._extract(payload, self._correlation_keys) or str(event_id)
        idempotency_key = self._extract(payload, self._idempotency_keys) or f"{self.source_module}:{event_id}"
        causation_id = self._extract(payload, ("causation_id", "causationId"))
        occurred_at = row["occurred_at"]
        if not isinstance(occurred_at, datetime):  # pragma: no cover - defensive
            raise TypeError("occurred_at must be datetime")
        return EventEnvelope(
            envelope_version=ENVELOPE_VERSION,
            source_module=self.source_module,
            event_id=event_id,
            event_type=str(row["event_type"]),
            schema_version=str(row["schema_version"]),
            occurred_at=occurred_at,
            aggregate_type=str(row["aggregate_type"]),
            aggregate_id=UUID(str(row["aggregate_id"])),
            idempotency_key=idempotency_key,
            correlation_id=correlation_id,
            causation_id=causation_id,
            payload=payload,
        )

    def mark_published(self, event_id: UUID, published_at: datetime) -> None:
        self._conn.execute(
            update(self._table)
            .where(self._table.c.id == event_id, self._table.c.published_at.is_(None))
            .values(published_at=published_at, attempts=self._table.c.attempts + 1)
        )

    @staticmethod
    def _extract(payload: dict[str, Any], keys: tuple[str, ...]) -> str | None:
        for key in keys:
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
        return None


def m1_source_factory(connection: Connection) -> SqlAlchemyOutboxSource:
    return SqlAlchemyOutboxSource(
        connection=connection,
        table=M1_OUTBOX,
        source_module="github_integration",
        correlation_keys=("correlationId", "correlation_id"),
        idempotency_keys=("idempotencyKey", "idempotency_key"),
    )


def m2_source_factory(connection: Connection) -> SqlAlchemyOutboxSource:
    return SqlAlchemyOutboxSource(
        connection=connection,
        table=M2_OUTBOX,
        source_module="specification",
        correlation_keys=("scope_id", "correlation_id", "correlationId"),
        idempotency_keys=("idempotency_key", "idempotencyKey"),
    )


class SqlAlchemyOutboxStatsProvider:
    def __init__(self, *, engine: Engine, table: Table, source_module: str) -> None:
        self._engine = engine
        self._table = table
        self.source_module = source_module

    def unpublished_stats(self, now: datetime) -> tuple[int, float | None]:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(func.count(), func.min(self._table.c.occurred_at)).where(self._table.c.published_at.is_(None))
            ).one()
        count = int(row[0] or 0)
        oldest = row[1]
        if oldest is None or not isinstance(oldest, datetime):
            return count, None
        return count, max(0.0, (now - oldest).total_seconds())


def m1_stats_provider(engine: Engine) -> SqlAlchemyOutboxStatsProvider:
    return SqlAlchemyOutboxStatsProvider(engine=engine, table=M1_OUTBOX, source_module="github_integration")


def m2_stats_provider(engine: Engine) -> SqlAlchemyOutboxStatsProvider:
    return SqlAlchemyOutboxStatsProvider(engine=engine, table=M2_OUTBOX, source_module="specification")


def m3_approval_source_factory(connection: Connection) -> SqlAlchemyOutboxSource:
    return SqlAlchemyOutboxSource(
        connection=connection,
        table=M3_APPROVAL_OUTBOX,
        source_module="human_approval",
        correlation_keys=("correlationId", "correlation_id"),
        idempotency_keys=("idempotencyKey", "idempotency_key"),
    )


def m3_approval_stats_provider(engine: Engine) -> SqlAlchemyOutboxStatsProvider:
    return SqlAlchemyOutboxStatsProvider(
        engine=engine,
        table=M3_APPROVAL_OUTBOX,
        source_module="human_approval",
    )
