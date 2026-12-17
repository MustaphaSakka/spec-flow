from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Engine, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ...application.contracts import InboxStatus, ReplayConflictError, RetryPolicy
from ...application.ports import RecoveryReport, ReplayResult
from .tables import audit_log, dead_letters, inbox_messages, relay_attempts, replay_commands


class SqlAlchemyEventDeliveryMaintenanceStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def recover_expired_leases(self, now: datetime, retry_policy: RetryPolicy, rng: random.Random) -> RecoveryReport:
        requeued = 0
        dead_lettered = 0
        with self._engine.begin() as connection:
            rows = (
                connection.execute(
                    select(inbox_messages)
                    .where(
                        inbox_messages.c.status == InboxStatus.PROCESSING.value,
                        inbox_messages.c.lease_expires_at.is_not(None),
                        inbox_messages.c.lease_expires_at < now,
                    )
                    .order_by(inbox_messages.c.lease_expires_at, inbox_messages.c.id)
                    .limit(100)
                    .with_for_update(skip_locked=True)
                )
                .mappings()
                .all()
            )
            for row in rows:
                attempts = int(row["attempts"])
                max_attempts = int(row["max_attempts"])
                if attempts >= max_attempts:
                    connection.execute(
                        update(inbox_messages)
                        .where(inbox_messages.c.id == row["id"])
                        .values(
                            status=InboxStatus.DEAD_LETTERED.value,
                            last_error_code="RETRIES_EXHAUSTED",
                            last_error_at=now,
                            lease_expires_at=None,
                        )
                    )
                    connection.execute(
                        pg_insert(dead_letters).values(
                            id=uuid4(),
                            inbox_message_id=row["id"],
                            consumer_name=str(row["consumer_name"]),
                            source_module=str(row["source_module"]),
                            source_event_id=row["source_event_id"],
                            event_type=str(row["event_type"]),
                            schema_version=str(row["schema_version"]),
                            payload=row["payload"],
                            failure_code="LEASE_EXPIRED_RETRIES_EXHAUSTED",
                            failure_message="lease expired after maximum attempts",
                            attempts=attempts,
                            failed_at=now,
                            replay_count=0,
                        )
                    )
                    dead_lettered += 1
                else:
                    delay = retry_policy.delay_seconds(attempts, rng)
                    connection.execute(
                        update(inbox_messages)
                        .where(inbox_messages.c.id == row["id"])
                        .values(
                            status=InboxStatus.PENDING.value,
                            next_attempt_at=now + timedelta(seconds=delay),
                            lease_owner=None,
                            lease_expires_at=None,
                            last_error_code="LEASE_EXPIRED",
                            last_error_at=now,
                        )
                    )
                    requeued += 1
        return RecoveryReport(requeued=requeued, dead_lettered=dead_lettered)

    def inbox_counts(self, now: datetime, overdue_seconds: int) -> tuple[int, int, int]:
        with self._engine.connect() as connection:
            pending = int(
                connection.execute(
                    select(func.count())
                    .select_from(inbox_messages)
                    .where(inbox_messages.c.status == InboxStatus.PENDING.value)
                ).scalar_one()
            )
            expired_leases = int(
                connection.execute(
                    select(func.count())
                    .select_from(inbox_messages)
                    .where(
                        inbox_messages.c.status == InboxStatus.PROCESSING.value,
                        inbox_messages.c.lease_expires_at.is_not(None),
                        inbox_messages.c.lease_expires_at < now,
                    )
                ).scalar_one()
            )
            overdue = int(
                connection.execute(
                    select(func.count())
                    .select_from(inbox_messages)
                    .where(
                        inbox_messages.c.status == InboxStatus.PENDING.value,
                        inbox_messages.c.next_attempt_at <= now - timedelta(seconds=overdue_seconds),
                    )
                ).scalar_one()
            )
        return pending, expired_leases, overdue

    def count_unresolved_dead_letters(self) -> int:
        with self._engine.connect() as connection:
            return int(
                connection.execute(
                    select(func.count()).select_from(dead_letters).where(dead_letters.c.replayed_at.is_(None))
                ).scalar_one()
            )

    def count_exhausted_relay_attempts(self, max_attempts: int) -> int:
        with self._engine.connect() as connection:
            return int(
                connection.execute(
                    select(func.count()).select_from(relay_attempts).where(relay_attempts.c.attempts >= max_attempts)
                ).scalar_one()
            )

    def record_replay_rejected(
        self,
        dead_letter_id: UUID,
        actor_id: str,
        idempotency_key: str,
        reason_code: str,
        now: datetime,
    ) -> None:
        with self._engine.begin() as connection:
            connection.execute(
                pg_insert(audit_log).values(
                    id=uuid4(),
                    occurred_at=now,
                    actor_id=actor_id,
                    action="dead_letter_replay_rejected",
                    subject=str(dead_letter_id),
                    details={
                        "idempotency_key": idempotency_key,
                        "reason_code": reason_code,
                    },
                )
            )

    def replay_dead_letter(
        self,
        dead_letter_id: UUID,
        actor_id: str,
        idempotency_key: str,
        now: datetime,
    ) -> ReplayResult:
        with self._engine.begin() as connection:
            existing = (
                connection.execute(
                    select(
                        replay_commands.c.dead_letter_id,
                        replay_commands.c.actor_id,
                        replay_commands.c.result,
                    ).where(replay_commands.c.idempotency_key == idempotency_key)
                )
                .mappings()
                .first()
            )
            if existing is not None:
                if str(existing["dead_letter_id"]) != str(dead_letter_id) or str(existing["actor_id"]) != actor_id:
                    raise ReplayConflictError("idempotency key is already bound to another dead letter or actor")
                raw = existing["result"]
                if not isinstance(raw, dict):
                    raise ValueError("invalid stored replay result")
                return ReplayResult(
                    dead_letter_id=UUID(str(raw["dead_letter_id"])),
                    inbox_message_id=UUID(str(raw["inbox_message_id"])),
                    replayed=bool(raw["replayed"]),
                    already_replayed=bool(raw["already_replayed"]),
                )
            letter = (
                connection.execute(select(dead_letters).where(dead_letters.c.id == dead_letter_id).with_for_update())
                .mappings()
                .first()
            )
            if letter is None:
                raise LookupError("dead letter not found")
            inbox_id = UUID(str(letter["inbox_message_id"]))
            if letter["replayed_at"] is not None:
                result = ReplayResult(
                    dead_letter_id=dead_letter_id, inbox_message_id=inbox_id, replayed=False, already_replayed=True
                )
            else:
                status_result = connection.execute(
                    update(inbox_messages)
                    .where(
                        inbox_messages.c.id == inbox_id,
                        inbox_messages.c.status == InboxStatus.DEAD_LETTERED.value,
                    )
                    .values(
                        status=InboxStatus.PENDING.value,
                        attempts=0,
                        next_attempt_at=now,
                        lease_owner=None,
                        lease_expires_at=None,
                        last_error_code=None,
                        last_error_at=None,
                        processed_at=None,
                    )
                )
                if status_result.rowcount != 1:
                    raise ValueError("dead letter inbox message is not in DEAD_LETTERED state")
                connection.execute(
                    update(dead_letters)
                    .where(dead_letters.c.id == dead_letter_id)
                    .values(replayed_at=now, replay_count=dead_letters.c.replay_count + 1)
                )
                result = ReplayResult(
                    dead_letter_id=dead_letter_id, inbox_message_id=inbox_id, replayed=True, already_replayed=False
                )
            result_json: dict[str, Any] = {
                "dead_letter_id": str(result.dead_letter_id),
                "inbox_message_id": str(result.inbox_message_id),
                "replayed": result.replayed,
                "already_replayed": result.already_replayed,
            }
            connection.execute(
                pg_insert(replay_commands).values(
                    idempotency_key=idempotency_key,
                    dead_letter_id=dead_letter_id,
                    actor_id=actor_id,
                    result=result_json,
                    created_at=now,
                )
            )
            connection.execute(
                pg_insert(audit_log).values(
                    id=uuid4(),
                    occurred_at=now,
                    actor_id=actor_id,
                    action="dead_letter_replayed",
                    subject=str(dead_letter_id),
                    details={"inbox_message_id": str(inbox_id), "idempotency_key": idempotency_key},
                )
            )
            return result
