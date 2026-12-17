from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping

from ...application.contracts import (
    ENVELOPE_VERSION,
    EventEnvelope,
    InboxMessage,
    InboxStatus,
)
from .tables import dead_letters, inbox_messages


def _require_datetime(value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("expected datetime from database")
    return value


def _optional_datetime(value: Any) -> datetime | None:
    return _require_datetime(value) if value is not None else None


def row_to_inbox_message(row: RowMapping) -> InboxMessage:
    envelope = EventEnvelope(
        envelope_version=str(row["envelope_version"] or ENVELOPE_VERSION),
        source_module=str(row["source_module"]),
        event_id=UUID(str(row["source_event_id"])),
        event_type=str(row["event_type"]),
        schema_version=str(row["schema_version"]),
        occurred_at=_require_datetime(row["occurred_at"]),
        aggregate_type=str(row["aggregate_type"]),
        aggregate_id=UUID(str(row["aggregate_id"])),
        idempotency_key=str(row["idempotency_key"]),
        correlation_id=str(row["correlation_id"]),
        causation_id=str(row["causation_id"]) if row["causation_id"] is not None else None,
        payload=dict(row["payload"]) if isinstance(row["payload"], dict) else {},
    )
    return InboxMessage(
        id=UUID(str(row["id"])),
        consumer_name=str(row["consumer_name"]),
        envelope=envelope,
        status=InboxStatus(str(row["status"])),
        attempts=int(row["attempts"]),
        max_attempts=int(row["max_attempts"]),
        received_at=_require_datetime(row["received_at"]),
        next_attempt_at=_require_datetime(row["next_attempt_at"]),
        lease_owner=str(row["lease_owner"]) if row["lease_owner"] is not None else None,
        lease_epoch=int(row["lease_epoch"]),
        lease_expires_at=_optional_datetime(row["lease_expires_at"]),
        last_error_code=str(row["last_error_code"]) if row["last_error_code"] is not None else None,
        processed_at=_optional_datetime(row["processed_at"]),
    )


class SqlAlchemyInboxParticipant:
    """Participant transactionnel : exécuté sur la connexion de la transaction métier du consommateur."""

    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    def mark_processed(self, message_id: UUID, lease_owner: str, lease_epoch: int, processed_at: datetime) -> bool:
        result = self._conn.execute(
            update(inbox_messages)
            .where(
                inbox_messages.c.id == message_id,
                inbox_messages.c.status == InboxStatus.PROCESSING.value,
                inbox_messages.c.lease_owner == lease_owner,
                inbox_messages.c.lease_epoch == lease_epoch,
            )
            .values(
                status=InboxStatus.PROCESSED.value,
                processed_at=processed_at,
                lease_expires_at=None,
                last_error_code=None,
                last_error_at=None,
            )
        )
        return result.rowcount == 1


class SqlAlchemyInboxWorkerStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def claim_next(
        self, consumer_name: str, worker_id: str, now: datetime, lease_ttl_seconds: int
    ) -> InboxMessage | None:
        with self._engine.begin() as connection:
            row = (
                connection.execute(
                    select(inbox_messages)
                    .where(
                        inbox_messages.c.consumer_name == consumer_name,
                        inbox_messages.c.attempts < inbox_messages.c.max_attempts,
                        or_(
                            and_(
                                inbox_messages.c.status == InboxStatus.PENDING.value,
                                inbox_messages.c.next_attempt_at <= now,
                            ),
                            and_(
                                inbox_messages.c.status == InboxStatus.PROCESSING.value,
                                inbox_messages.c.lease_expires_at.is_not(None),
                                inbox_messages.c.lease_expires_at < now,
                            ),
                        ),
                    )
                    .order_by(
                        inbox_messages.c.next_attempt_at,
                        inbox_messages.c.received_at,
                        inbox_messages.c.id,
                    )
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .first()
            )
            if row is None:
                return None
            new_attempts = int(row["attempts"]) + 1
            new_epoch = int(row["lease_epoch"]) + 1
            lease_expires = now + timedelta(seconds=lease_ttl_seconds)
            connection.execute(
                update(inbox_messages)
                .where(inbox_messages.c.id == row["id"])
                .values(
                    status=InboxStatus.PROCESSING.value,
                    attempts=new_attempts,
                    lease_owner=worker_id,
                    lease_epoch=new_epoch,
                    lease_expires_at=lease_expires,
                )
            )
            updated = dict(row)
            updated["status"] = InboxStatus.PROCESSING.value
            updated["attempts"] = new_attempts
            updated["lease_owner"] = worker_id
            updated["lease_epoch"] = new_epoch
            updated["lease_expires_at"] = lease_expires
            # RowMapping n'est pas mutable : reconstruit un mapping simple compatible.
            return _build_message_from_dict(updated)

    def extend_lease(self, message_id: UUID, lease_owner: str, lease_epoch: int, new_expiry: datetime) -> bool:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(inbox_messages)
                .where(
                    inbox_messages.c.id == message_id,
                    inbox_messages.c.status == InboxStatus.PROCESSING.value,
                    inbox_messages.c.lease_owner == lease_owner,
                    inbox_messages.c.lease_epoch == lease_epoch,
                )
                .values(lease_expires_at=new_expiry)
            )
            return result.rowcount == 1

    def record_retry(
        self,
        message_id: UUID,
        lease_owner: str,
        lease_epoch: int,
        next_attempt_at: datetime,
        error_code: str,
        now: datetime,
    ) -> bool:
        with self._engine.begin() as connection:
            result = connection.execute(
                update(inbox_messages)
                .where(
                    inbox_messages.c.id == message_id,
                    inbox_messages.c.status == InboxStatus.PROCESSING.value,
                    inbox_messages.c.lease_owner == lease_owner,
                    inbox_messages.c.lease_epoch == lease_epoch,
                )
                .values(
                    status=InboxStatus.PENDING.value,
                    next_attempt_at=next_attempt_at,
                    lease_owner=None,
                    lease_expires_at=None,
                    last_error_code=error_code,
                    last_error_at=now,
                )
            )
            return result.rowcount == 1

    def dead_letter(
        self,
        message_id: UUID,
        lease_owner: str,
        lease_epoch: int,
        failure_code: str,
        failure_message: str,
        now: datetime,
    ) -> bool:
        with self._engine.begin() as connection:
            row = (
                connection.execute(
                    select(inbox_messages)
                    .where(
                        inbox_messages.c.id == message_id,
                        inbox_messages.c.status == InboxStatus.PROCESSING.value,
                        inbox_messages.c.lease_owner == lease_owner,
                        inbox_messages.c.lease_epoch == lease_epoch,
                    )
                    .with_for_update()
                )
                .mappings()
                .first()
            )
            if row is None:
                return False
            connection.execute(
                update(inbox_messages)
                .where(inbox_messages.c.id == message_id)
                .values(
                    status=InboxStatus.DEAD_LETTERED.value,
                    last_error_code=failure_code,
                    last_error_at=now,
                    lease_expires_at=None,
                )
            )
            connection.execute(
                pg_insert(dead_letters).values(
                    id=uuid4(),
                    inbox_message_id=message_id,
                    consumer_name=str(row["consumer_name"]),
                    source_module=str(row["source_module"]),
                    source_event_id=row["source_event_id"],
                    event_type=str(row["event_type"]),
                    schema_version=str(row["schema_version"]),
                    payload=row["payload"],
                    failure_code=failure_code,
                    failure_message=failure_message,
                    attempts=int(row["attempts"]),
                    failed_at=now,
                    replay_count=0,
                )
            )
            return True


def _build_message_from_dict(data: dict[str, Any]) -> InboxMessage:
    envelope = EventEnvelope(
        envelope_version=str(data["envelope_version"] or ENVELOPE_VERSION),
        source_module=str(data["source_module"]),
        event_id=UUID(str(data["source_event_id"])),
        event_type=str(data["event_type"]),
        schema_version=str(data["schema_version"]),
        occurred_at=_require_datetime(data["occurred_at"]),
        aggregate_type=str(data["aggregate_type"]),
        aggregate_id=UUID(str(data["aggregate_id"])),
        idempotency_key=str(data["idempotency_key"]),
        correlation_id=str(data["correlation_id"]),
        causation_id=str(data["causation_id"]) if data.get("causation_id") is not None else None,
        payload=dict(data["payload"]) if isinstance(data.get("payload"), dict) else {},
    )
    return InboxMessage(
        id=UUID(str(data["id"])),
        consumer_name=str(data["consumer_name"]),
        envelope=envelope,
        status=InboxStatus(str(data["status"])),
        attempts=int(data["attempts"]),
        max_attempts=int(data["max_attempts"]),
        received_at=_require_datetime(data["received_at"]),
        next_attempt_at=_require_datetime(data["next_attempt_at"]),
        lease_owner=str(data["lease_owner"]) if data.get("lease_owner") is not None else None,
        lease_epoch=int(data["lease_epoch"]),
        lease_expires_at=_optional_datetime(data.get("lease_expires_at")),
        last_error_code=str(data["last_error_code"]) if data.get("last_error_code") is not None else None,
        processed_at=_optional_datetime(data.get("processed_at")),
    )
