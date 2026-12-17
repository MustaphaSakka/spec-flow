from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ...shared.clock import Clock
from .contracts import RetryPolicy
from .observability import DeliveryLogger, DeliveryMetrics
from .ports import RelayUnitOfWorkFactory, SubscriptionRegistry


@dataclass
class RelayRunStats:
    published: int = 0
    inbox_inserted: int = 0
    duplicates_ignored: int = 0
    failures: int = 0


class OutboxRelay:
    """Relais transactionnel outbox → inbox (at-least-once, remise atomique par événement)."""

    def __init__(
        self,
        *,
        uow_factory: RelayUnitOfWorkFactory,
        subscriptions: SubscriptionRegistry,
        clock: Clock,
        logger: DeliveryLogger,
        metrics: DeliveryMetrics,
        relay_retry_policy: RetryPolicy | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._subscriptions = subscriptions
        self._clock = clock
        self._logger = logger
        self._metrics = metrics
        self._retry_policy = relay_retry_policy or RetryPolicy()
        self._rng = rng or random.Random()

    def run_once(self, *, max_events_per_source: int = 100) -> RelayRunStats:
        stats = RelayRunStats()
        # Découvre le nombre de sources via une transaction vide.
        probe = self._uow_factory.create()
        probe.begin()
        try:
            source_count = len(probe.sources)
        finally:
            probe.rollback()
        for index in range(source_count):
            processed_for_source = 0
            while processed_for_source < max_events_per_source:
                if not self._relay_one(index, stats):
                    break
                processed_for_source += 1
        return stats

    def _relay_one(self, source_index: int, stats: RelayRunStats) -> bool:
        now = self._clock.now()
        uow = self._uow_factory.create()
        uow.begin()
        source_module = ""
        event_id: UUID | None = None
        try:
            source = uow.sources[source_index]
            source_module = source.source_module
            envelope = source.claim_one_unpublished(now)
            if envelope is None:
                uow.rollback()
                return False
            event_id = envelope.event_id
            subscriptions = self._subscriptions.subscriptions_for(envelope.source_module, envelope.event_type)
            if not subscriptions:
                source.mark_published(envelope.event_id, now)
                uow.commit()
                stats.published += 1
                self._metrics.increment("outbox_events_published_total")
                self._logger.info(
                    "event_relayed",
                    source_module=envelope.source_module,
                    event_id=str(envelope.event_id),
                    event_type=envelope.event_type,
                    consumers=0,
                )
                return True
            for subscription in subscriptions:
                inserted = uow.inbox.insert_if_absent(
                    subscription.consumer_name,
                    envelope,
                    subscription.max_attempts,
                    now,
                )
                if inserted:
                    stats.inbox_inserted += 1
                    self._metrics.increment("inbox_events_inserted_total")
                else:
                    stats.duplicates_ignored += 1
                    self._metrics.increment("inbox_duplicates_ignored_total")
            source.mark_published(envelope.event_id, now)
            uow.commit()
            stats.published += 1
            self._metrics.increment("outbox_events_published_total")
            self._logger.info(
                "event_relayed",
                source_module=envelope.source_module,
                event_id=str(envelope.event_id),
                event_type=envelope.event_type,
                consumers=len(subscriptions),
            )
            return True
        except Exception as exc:
            uow.rollback()
            stats.failures += 1
            self._metrics.increment("outbox_relay_failures_total")
            self._logger.error(
                "event_relay_failed",
                source_module=source_module,
                event_id=str(event_id) if event_id is not None else None,
                error_type=type(exc).__name__,
            )
            if event_id is not None:
                self._record_failure(source_module, event_id, now)
            return False

    def _record_failure(self, source_module: str, event_id: UUID, now: datetime) -> None:
        try:
            failure_uow = self._uow_factory.create()
            failure_uow.begin()
            try:
                failure_uow.record_relay_failure(
                    source_module,
                    event_id,
                    now,
                    self._retry_policy.max_attempts,
                )
                failure_uow.commit()
            except Exception:
                failure_uow.rollback()
        except Exception:
            return
