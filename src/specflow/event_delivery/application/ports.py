from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from .contracts import EventEnvelope, InboxMessage, RetryPolicy, Subscription


class OutboxSourcePort(Protocol):
    """Adaptateur d'une outbox productrice, lié à la transaction du relais (aucun commit autonome)."""

    source_module: str

    def claim_one_unpublished(self, now: datetime, *, max_attempts: int | None = None) -> EventEnvelope | None: ...

    def mark_published(self, event_id: UUID, published_at: datetime) -> None: ...


class RelayInboxPort(Protocol):
    def insert_if_absent(
        self, consumer_name: str, envelope: EventEnvelope, max_attempts: int, received_at: datetime
    ) -> bool: ...


class RelayUnitOfWork(Protocol):
    @property
    def sources(self) -> Sequence[OutboxSourcePort]: ...

    @property
    def inbox(self) -> RelayInboxPort: ...

    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

    def relay_attempt_is_due(
        self,
        source_module: str,
        event_id: UUID,
        now: datetime,
        max_attempts: int | None = None,
    ) -> bool: ...

    def record_relay_failure(
        self,
        source_module: str,
        event_id: UUID,
        now: datetime,
        max_attempts: int,
        *,
        permanent: bool = False,
    ) -> RelayFailureOutcome: ...

    def dead_letter_relay_event(
        self,
        envelope: EventEnvelope,
        subscriptions: Sequence[Subscription],
        failure_code: str,
        failure_message: str,
        attempts: int,
        now: datetime,
    ) -> int: ...


@dataclass(frozen=True, slots=True)
class RelayFailureOutcome:
    attempts: int
    exhausted: bool
    next_attempt_at: datetime
    error_code: str = "RELAY_FAILURE"


class RelayUnitOfWorkFactory(Protocol):
    def create(self) -> RelayUnitOfWork: ...


class SubscriptionRegistry(Protocol):
    def subscriptions_for(self, source_module: str, event_type: str) -> tuple[Subscription, ...]: ...


class InboxWorkerStore(Protocol):
    def claim_next(
        self, consumer_name: str, worker_id: str, now: datetime, lease_ttl_seconds: int
    ) -> InboxMessage | None: ...

    def extend_lease(self, message_id: UUID, lease_owner: str, lease_epoch: int, new_expiry: datetime) -> bool: ...

    def record_retry(
        self,
        message_id: UUID,
        lease_owner: str,
        lease_epoch: int,
        next_attempt_at: datetime,
        error_code: str,
        now: datetime,
    ) -> bool: ...

    def dead_letter(
        self,
        message_id: UUID,
        lease_owner: str,
        lease_epoch: int,
        failure_code: str,
        failure_message: str,
        now: datetime,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    requeued: int
    dead_lettered: int
    skipped_lease_lost: int = 0


@dataclass(frozen=True, slots=True)
class ReplayResult:
    dead_letter_id: UUID
    inbox_message_id: UUID
    replayed: bool
    already_replayed: bool


class EventingMaintenanceStore(Protocol):
    def recover_expired_leases(
        self, now: datetime, retry_policy: RetryPolicy, rng: random.Random
    ) -> RecoveryReport: ...

    def replay_dead_letter(
        self,
        dead_letter_id: UUID,
        actor_id: str,
        idempotency_key: str,
        now: datetime,
    ) -> ReplayResult: ...

    def record_replay_rejected(
        self,
        dead_letter_id: UUID,
        actor_id: str,
        idempotency_key: str,
        reason_code: str,
        now: datetime,
    ) -> None: ...


class OutboxStatsProvider(Protocol):
    source_module: str

    def unpublished_stats(self, now: datetime) -> tuple[int, float | None]:
        """Retourne (nombre non publiés, âge max en secondes ou None)."""
        ...


@dataclass(frozen=True, slots=True)
class ReconciliationReport:
    outbox_unpublished: dict[str, int]
    outbox_oldest_age_seconds: dict[str, float | None]
    inbox_pending: int
    inbox_processing_expired_leases: int
    inbox_overdue: int
    dead_letters_unresolved: int
    relay_attempts_exhausted: int
    alerts: tuple[str, ...]


class EventingReportingStore(Protocol):
    def inbox_counts(self, now: datetime, overdue_seconds: int) -> tuple[int, int, int]:
        """(pending, processing_with_expired_lease, overdue_pending)."""
        ...

    def count_unresolved_dead_letters(self) -> int: ...

    def count_exhausted_relay_attempts(self, max_attempts: int) -> int: ...


class EventDeliveryMaintenanceStore(EventingMaintenanceStore, EventingReportingStore, Protocol):
    pass
