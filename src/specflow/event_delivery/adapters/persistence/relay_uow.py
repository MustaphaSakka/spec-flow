from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, Transaction, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ...application.contracts import ENVELOPE_VERSION, EventEnvelope, InboxStatus
from ...application.ports import OutboxSourcePort, RelayInboxPort, RelayUnitOfWork
from .tables import inbox_messages, relay_attempts

SourceFactory = Callable[[Connection], OutboxSourcePort]


def _payload_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return "sha256:" + sha256(encoded).hexdigest()


class SqlAlchemyRelayInbox:
    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    def insert_if_absent(
        self,
        consumer_name: str,
        envelope: EventEnvelope,
        max_attempts: int,
        received_at: datetime,
    ) -> bool:
        statement = (
            pg_insert(inbox_messages)
            .values(
                id=uuid4(),
                consumer_name=consumer_name,
                source_module=envelope.source_module,
                source_event_id=envelope.event_id,
                envelope_version=envelope.envelope_version or ENVELOPE_VERSION,
                event_type=envelope.event_type,
                schema_version=envelope.schema_version,
                occurred_at=envelope.occurred_at,
                aggregate_type=envelope.aggregate_type,
                aggregate_id=envelope.aggregate_id,
                idempotency_key=envelope.idempotency_key,
                correlation_id=envelope.correlation_id,
                causation_id=envelope.causation_id,
                payload=envelope.payload,
                payload_hash=_payload_hash(envelope.payload),
                received_at=received_at,
                status=InboxStatus.PENDING.value,
                attempts=0,
                max_attempts=max_attempts,
                next_attempt_at=received_at,
                lease_epoch=0,
            )
            .on_conflict_do_nothing(index_elements=["consumer_name", "source_module", "source_event_id"])
            .returning(inbox_messages.c.id)
        )
        row = self._conn.execute(statement).first()
        return row is not None


class SqlAlchemyRelayUnitOfWork:
    """Transaction de remise : sources outbox + inbox partagent une seule connexion/transaction."""

    def __init__(self, engine: Engine, source_factories: Sequence[SourceFactory]) -> None:
        self._engine = engine
        self._source_factories = tuple(source_factories)
        self._conn: Connection | None = None
        self._tx: Transaction | None = None
        self._sources: tuple[OutboxSourcePort, ...] = ()
        self._inbox: RelayInboxPort | None = None

    def begin(self) -> None:
        if self._tx is not None:
            raise RuntimeError("relay unit of work already begun")
        connection = self._engine.connect()
        self._conn = connection
        self._tx = connection.begin()
        self._sources = tuple(factory(connection) for factory in self._source_factories)
        self._inbox = SqlAlchemyRelayInbox(connection)

    def commit(self) -> None:
        if self._tx is None or self._conn is None:
            raise RuntimeError("relay unit of work not begun")
        tx, conn = self._tx, self._conn
        try:
            tx.commit()
        except Exception:
            if tx.is_active:
                tx.rollback()
            raise
        finally:
            conn.close()
            self._reset()

    def rollback(self) -> None:
        tx, conn = self._tx, self._conn
        self._reset()
        if tx is not None and tx.is_active:
            try:
                tx.rollback()
            finally:
                if conn is not None:
                    conn.close()
        elif conn is not None:
            conn.close()

    def _reset(self) -> None:
        self._conn = None
        self._tx = None
        self._sources = ()
        self._inbox = None

    @property
    def sources(self) -> Sequence[OutboxSourcePort]:
        return self._sources

    @property
    def inbox(self) -> RelayInboxPort:
        if self._inbox is None:
            raise RuntimeError("relay unit of work not begun")
        return self._inbox

    def _connection(self) -> Connection:
        if self._conn is None:
            raise RuntimeError("relay unit of work not begun")
        return self._conn

    def relay_attempt_is_due(self, source_module: str, event_id: UUID, now: datetime) -> bool:
        row = (
            self._connection()
            .execute(
                select(relay_attempts.c.next_attempt_at).where(
                    relay_attempts.c.source_module == source_module,
                    relay_attempts.c.event_id == event_id,
                )
            )
            .first()
        )
        if row is None:
            return True
        next_attempt = row[0]
        if not isinstance(next_attempt, datetime):
            return True
        return now >= next_attempt

    def record_relay_failure(self, source_module: str, event_id: UUID, now: datetime, max_attempts: int) -> None:
        current = (
            self._connection()
            .execute(
                select(relay_attempts.c.attempts).where(
                    relay_attempts.c.source_module == source_module,
                    relay_attempts.c.event_id == event_id,
                )
            )
            .first()
        )
        attempts = int(current[0]) + 1 if current is not None else 1
        next_attempt = now + timedelta(seconds=min(300, 2 ** min(attempts, 8)))
        statement = (
            pg_insert(relay_attempts)
            .values(
                source_module=source_module,
                event_id=event_id,
                attempts=attempts,
                next_attempt_at=next_attempt,
                last_error_code="RELAY_FAILURE",
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=["source_module", "event_id"],
                set_={
                    "attempts": attempts,
                    "next_attempt_at": next_attempt,
                    "last_error_code": "RELAY_FAILURE",
                    "updated_at": now,
                },
            )
        )
        self._connection().execute(statement)
        _ = max_attempts


class SqlAlchemyRelayUnitOfWorkFactory:
    def __init__(self, engine: Engine, source_factories: Sequence[SourceFactory]) -> None:
        self._engine = engine
        self._source_factories = tuple(source_factories)

    def create(self) -> RelayUnitOfWork:
        return SqlAlchemyRelayUnitOfWork(self._engine, self._source_factories)


__all__ = ["SqlAlchemyRelayUnitOfWorkFactory"]
