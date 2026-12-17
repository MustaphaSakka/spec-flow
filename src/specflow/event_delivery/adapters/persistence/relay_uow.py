from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import Connection, Engine, Transaction, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ...application.contracts import ENVELOPE_VERSION, EventEnvelope, InboxStatus, Subscription
from ...application.ports import (
    OutboxSourcePort,
    RelayFailureOutcome,
    RelayInboxPort,
    RelayUnitOfWork,
)
from .tables import dead_letters, inbox_messages, relay_attempts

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

    def relay_attempt_is_due(
        self,
        source_module: str,
        event_id: UUID,
        now: datetime,
        max_attempts: int | None = None,
    ) -> bool:
        row = (
            self._connection()
            .execute(
                select(relay_attempts.c.next_attempt_at, relay_attempts.c.attempts).where(
                    relay_attempts.c.source_module == source_module,
                    relay_attempts.c.event_id == event_id,
                )
            )
            .first()
        )
        if row is None:
            return True
        next_attempt = row[0]
        attempts = int(row[1])
        if max_attempts is not None and attempts >= max_attempts:
            return False
        if not isinstance(next_attempt, datetime):
            return True
        return now >= next_attempt

    def record_relay_failure(
        self,
        source_module: str,
        event_id: UUID,
        now: datetime,
        max_attempts: int,
        *,
        permanent: bool = False,
    ) -> RelayFailureOutcome:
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
        exhausted = permanent or attempts >= max_attempts
        if permanent:
            error_code = "RELAY_PERMANENT_ERROR"
        elif exhausted:
            error_code = "RELAY_RETRIES_EXHAUSTED"
        else:
            error_code = "RELAY_FAILURE"
        next_attempt = now if exhausted else now + timedelta(seconds=min(300, 2 ** min(attempts, 8)))
        statement = (
            pg_insert(relay_attempts)
            .values(
                source_module=source_module,
                event_id=event_id,
                attempts=attempts,
                next_attempt_at=next_attempt,
                last_error_code=error_code,
                updated_at=now,
            )
            .on_conflict_do_update(
                index_elements=["source_module", "event_id"],
                set_={
                    "attempts": attempts,
                    "next_attempt_at": next_attempt,
                    "last_error_code": error_code,
                    "updated_at": now,
                },
            )
        )
        self._connection().execute(statement)
        return RelayFailureOutcome(
            attempts=attempts,
            exhausted=exhausted,
            next_attempt_at=next_attempt,
            error_code=error_code,
        )

    def dead_letter_relay_event(
        self,
        envelope: EventEnvelope,
        subscriptions: Sequence[Subscription],
        failure_code: str,
        failure_message: str,
        attempts: int,
        now: datetime,
    ) -> int:
        inserted_letters = 0
        payload_hash = _payload_hash(envelope.payload)
        for subscription in subscriptions:
            inbox_id = uuid5(
                NAMESPACE_URL,
                f"specflow:relay-dlq:{envelope.source_module}:{envelope.event_id}:{subscription.consumer_name}",
            )
            inserted = (
                self._connection()
                .execute(
                    pg_insert(inbox_messages)
                    .values(
                        id=inbox_id,
                        consumer_name=subscription.consumer_name,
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
                        payload_hash=payload_hash,
                        received_at=now,
                        status=InboxStatus.DEAD_LETTERED.value,
                        attempts=0,
                        max_attempts=subscription.max_attempts,
                        next_attempt_at=now,
                        lease_epoch=0,
                        last_error_code=failure_code,
                        last_error_at=now,
                    )
                    .on_conflict_do_nothing(index_elements=["consumer_name", "source_module", "source_event_id"])
                    .returning(inbox_messages.c.id)
                )
                .first()
            )
            if inserted is None:
                continue
            self._connection().execute(
                pg_insert(dead_letters).values(
                    id=uuid4(),
                    inbox_message_id=inbox_id,
                    consumer_name=subscription.consumer_name,
                    source_module=envelope.source_module,
                    source_event_id=envelope.event_id,
                    event_type=envelope.event_type,
                    schema_version=envelope.schema_version,
                    payload=envelope.payload,
                    failure_code=failure_code,
                    failure_message=failure_message[:500],
                    attempts=attempts,
                    failed_at=now,
                    replay_count=0,
                )
            )
            inserted_letters += 1
        return inserted_letters


class SqlAlchemyRelayUnitOfWorkFactory:
    def __init__(self, engine: Engine, source_factories: Sequence[SourceFactory]) -> None:
        self._engine = engine
        self._source_factories = tuple(source_factories)

    def create(self) -> RelayUnitOfWork:
        return SqlAlchemyRelayUnitOfWork(self._engine, self._source_factories)


__all__ = ["SqlAlchemyRelayUnitOfWorkFactory"]
