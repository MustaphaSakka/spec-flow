from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ...shared.clock import Clock
from ...shared.tracing import NoOpTracer, TechnicalTracer
from .contracts import EventEnvelope, PermanentMessageError, RetryPolicy, Subscription
from .observability import DeliveryLogger, DeliveryMetrics
from .ports import RelayFailureOutcome, RelayUnitOfWorkFactory, SubscriptionRegistry


@dataclass
class RelayRunStats:
    published: int = 0
    inbox_inserted: int = 0
    duplicates_ignored: int = 0
    failures: int = 0
    backoff_skipped: int = 0
    dead_lettered: int = 0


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
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._subscriptions = subscriptions
        self._clock = clock
        self._logger = logger
        self._metrics = metrics
        self._retry_policy = relay_retry_policy or RetryPolicy()
        self._rng = rng or random.Random()
        self._tracer = tracer if tracer is not None else NoOpTracer()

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
        envelope: EventEnvelope | None = None
        subscriptions: tuple[Subscription, ...] = ()
        with self._tracer.start_span("event.relay") as span:
            try:
                source = uow.sources[source_index]
                source_module = source.source_module
                span.set_attribute("source_module", source_module)
                envelope = source.claim_one_unpublished(now, max_attempts=self._retry_policy.max_attempts)
                if envelope is None:
                    uow.rollback()
                    span.set_attribute("outcome", "empty")
                    return False
                event_id = envelope.event_id
                span.set_attribute("event_id", str(event_id))
                span.set_attribute("correlation_id", envelope.correlation_id)
                span.set_attribute("event_type", envelope.event_type)
                if not uow.relay_attempt_is_due(source_module, event_id, now, self._retry_policy.max_attempts):
                    uow.rollback()
                    stats.backoff_skipped += 1
                    self._metrics.increment("outbox_relay_backoff_skipped_total")
                    self._logger.info(
                        "event_relay_backoff_skipped",
                        source_module=source_module,
                        event_id=str(event_id),
                        correlation_id=envelope.correlation_id,
                    )
                    span.set_attribute("outcome", "backoff_skipped")
                    return False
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
                        correlation_id=envelope.correlation_id,
                        consumers=0,
                    )
                    span.set_attribute("outcome", "published")
                    span.set_attribute("consumers", 0)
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
                    correlation_id=envelope.correlation_id,
                    consumers=len(subscriptions),
                )
                span.set_attribute("outcome", "published")
                span.set_attribute("consumers", len(subscriptions))
                return True
            except Exception as exc:
                uow.rollback()
                stats.failures += 1
                self._metrics.increment("outbox_relay_failures_total")
                span.record_exception(exc)
                span.set_attribute("outcome", "failed")
                self._logger.error(
                    "event_relay_failed",
                    source_module=source_module,
                    event_id=str(event_id) if event_id is not None else None,
                    error_type=type(exc).__name__,
                )
                if event_id is not None and source_module and envelope is not None:
                    dead_lettered = self._record_failure(
                        source_module,
                        event_id,
                        now,
                        envelope,
                        subscriptions,
                        exc,
                    )
                    if dead_lettered:
                        stats.dead_lettered += dead_lettered
                        span.set_attribute("outcome", "dead_lettered")
                return False

    def _record_failure(
        self,
        source_module: str,
        event_id: UUID,
        now: datetime,
        envelope: EventEnvelope,
        subscriptions: tuple[Subscription, ...],
        exc: Exception,
    ) -> int:
        permanent = isinstance(exc, (PermanentMessageError, ValueError, TypeError))
        outcome: RelayFailureOutcome
        try:
            failure_uow = self._uow_factory.create()
            failure_uow.begin()
            try:
                outcome = failure_uow.record_relay_failure(
                    source_module,
                    event_id,
                    now,
                    self._retry_policy.max_attempts,
                    permanent=permanent,
                )
                failure_uow.commit()
            except Exception:
                failure_uow.rollback()
                raise
        except Exception as record_exc:
            self._logger.error(
                "event_relay_failure_record_error",
                source_module=source_module,
                event_id=str(event_id),
                error_type=type(record_exc).__name__,
            )
            return 0
        if not outcome.exhausted:
            return 0
        dead_lettered = 0
        try:
            dlq_uow = self._uow_factory.create()
            dlq_uow.begin()
            try:
                if subscriptions:
                    dead_lettered = dlq_uow.dead_letter_relay_event(
                        envelope,
                        subscriptions,
                        outcome.error_code,
                        f"{type(exc).__name__}: {exc}",
                        outcome.attempts,
                        now,
                    )
                source = next(
                    (item for item in dlq_uow.sources if item.source_module == source_module),
                    None,
                )
                if source is not None:
                    source.mark_published(event_id, now)
                dlq_uow.commit()
            except Exception:
                dlq_uow.rollback()
                raise
        except Exception as dlq_exc:
            self._logger.error(
                "event_relay_dead_letter_error",
                source_module=source_module,
                event_id=str(event_id),
                error_type=type(dlq_exc).__name__,
            )
            return 0
        self._metrics.increment("outbox_relay_exhausted_total")
        if dead_lettered:
            self._metrics.increment("outbox_relay_dead_lettered_total", dead_lettered)
        self._logger.warning(
            "event_relay_exhausted",
            source_module=source_module,
            event_id=str(event_id),
            attempts=outcome.attempts,
            error_code=outcome.error_code,
            dead_lettered=dead_lettered,
            correlation_id=envelope.correlation_id,
        )
        return max(dead_lettered, 0)
