from __future__ import annotations

import random
import threading
import time
from datetime import timedelta

from ...shared.clock import Clock
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from .contracts import (
    InboxMessage,
    LeaseContext,
    LeaseLostError,
    MessageHandler,
    PermanentMessageError,
    RetryPolicy,
)
from .observability import DeliveryLogger, DeliveryMetrics
from .ports import InboxWorkerStore


class InboxWorker:
    """Worker de consommation d'inbox : claim, lease/heartbeat, fencing, retry et DLQ."""

    def __init__(
        self,
        *,
        store: InboxWorkerStore,
        handler: MessageHandler,
        consumer_name: str,
        worker_id: str,
        clock: Clock,
        logger: DeliveryLogger,
        metrics: DeliveryMetrics,
        lease_ttl_seconds: int = 30,
        heartbeat_interval_seconds: float = 10.0,
        retry_policy: RetryPolicy | None = None,
        rng: random.Random | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        if lease_ttl_seconds <= 0:
            raise ValueError("lease_ttl_seconds must be positive")
        self._store = store
        self._handler = handler
        self._consumer_name = consumer_name
        self._worker_id = worker_id
        self._clock = clock
        self._logger = logger
        self._metrics = metrics
        self._lease_ttl_seconds = lease_ttl_seconds
        self._heartbeat_interval = heartbeat_interval_seconds
        self._retry_policy = retry_policy or RetryPolicy()
        self._rng = rng or random.Random()
        self._tracer = tracer if tracer is not None else NoOpTracer()

    def run_once(self) -> bool:
        now = self._clock.now()
        with self._tracer.start_span(
            "event.inbox.claim",
            span_attributes(consumer=self._consumer_name, worker_id=self._worker_id),
        ) as claim_span:
            message = self._store.claim_next(
                self._consumer_name,
                self._worker_id,
                now,
                self._lease_ttl_seconds,
            )
            if message is None:
                claim_span.set_attribute("outcome", "empty")
                return False
            claim_span.set_attribute("inbox_id", str(message.id))
            claim_span.set_attribute("event_id", str(message.envelope.event_id))
            claim_span.set_attribute("correlation_id", message.envelope.correlation_id)
            claim_span.set_attribute("lease_epoch", message.lease_epoch)
            claim_span.set_attribute("outcome", "claimed")
        started = time.perf_counter()
        lease = LeaseContext(
            inbox_id=message.id,
            owner=message.lease_owner or self._worker_id,
            epoch=message.lease_epoch,
        )
        self._metrics.increment("inbox_claimed_total")
        self._logger.info(
            "event_inbox_claimed",
            inbox_id=str(message.id),
            consumer=self._consumer_name,
            source_module=message.envelope.source_module,
            event_id=str(message.envelope.event_id),
            event_type=message.envelope.event_type,
            schema_version=message.envelope.schema_version,
            attempt=message.attempts,
            lease_epoch=lease.epoch,
            correlation_id=message.envelope.correlation_id,
        )
        with self._tracer.start_span(
            "event.consume",
            span_attributes(
                consumer=self._consumer_name,
                inbox_id=str(message.id),
                source_module=message.envelope.source_module,
                event_id=str(message.envelope.event_id),
                event_type=message.envelope.event_type,
                correlation_id=message.envelope.correlation_id,
                attempt=message.attempts,
                lease_epoch=lease.epoch,
            ),
        ) as consume_span:
            stop_heartbeat = threading.Event()
            heartbeat_thread: threading.Thread | None = None
            if self._heartbeat_interval > 0 and self._heartbeat_interval < self._lease_ttl_seconds:
                heartbeat_thread = threading.Thread(
                    target=self._heartbeat_loop,
                    args=(message, lease, stop_heartbeat),
                    name=f"heartbeat-{message.id}",
                    daemon=True,
                )
                heartbeat_thread.start()
            try:
                self._handler.handle(message, lease)
            except LeaseLostError as exc:
                consume_span.record_exception(exc)
                consume_span.set_attribute("outcome", "lease_lost")
                self._metrics.increment("inbox_lease_lost_total")
                self._logger.warning(
                    "event_inbox_lease_lost",
                    inbox_id=str(message.id),
                    consumer=self._consumer_name,
                    event_id=str(message.envelope.event_id),
                    lease_epoch=lease.epoch,
                )
                return True
            except PermanentMessageError as exc:
                consume_span.record_exception(exc)
                consume_span.set_attribute("outcome", "dead_lettered_permanent")
                self._finish_dead_letter(message, lease, "PERMANENT_ERROR", str(exc) or type(exc).__name__)
                return True
            except Exception as exc:
                consume_span.record_exception(exc)
                outcome = self._handle_retryable_failure(message, lease, exc)
                consume_span.set_attribute("outcome", outcome)
                return True
            else:
                elapsed = time.perf_counter() - started
                consume_span.set_attribute("outcome", "processed")
                self._metrics.increment("inbox_processed_total")
                self._metrics.observe_seconds("inbox_processing_seconds", elapsed)
                self._logger.info(
                    "event_inbox_processed",
                    inbox_id=str(message.id),
                    consumer=self._consumer_name,
                    event_id=str(message.envelope.event_id),
                    event_type=message.envelope.event_type,
                    correlation_id=message.envelope.correlation_id,
                    duration_ms=round(elapsed * 1000, 3),
                )
                return True
            finally:
                stop_heartbeat.set()
                if heartbeat_thread is not None:
                    heartbeat_thread.join(timeout=1.0)

    def _heartbeat_loop(self, message: InboxMessage, lease: LeaseContext, stop: threading.Event) -> None:
        interval = self._heartbeat_interval
        while not stop.wait(interval):
            new_expiry = self._clock.now() + timedelta(seconds=self._lease_ttl_seconds)
            try:
                extended = self._store.extend_lease(message.id, lease.owner, lease.epoch, new_expiry)
            except Exception as exc:
                self._metrics.increment("inbox_heartbeat_failed_total")
                self._logger.warning(
                    "event_inbox_heartbeat_failed",
                    inbox_id=str(message.id),
                    consumer=self._consumer_name,
                    error_type=type(exc).__name__,
                )
                continue
            if not extended:
                self._metrics.increment("inbox_heartbeat_lost_total")
                self._logger.warning(
                    "event_inbox_heartbeat_lost",
                    inbox_id=str(message.id),
                    consumer=self._consumer_name,
                    lease_epoch=lease.epoch,
                )

    def _handle_retryable_failure(self, message: InboxMessage, lease: LeaseContext, exc: Exception) -> str:
        error_code = type(exc).__name__
        if message.attempts >= message.max_attempts:
            self._finish_dead_letter(message, lease, "RETRIES_EXHAUSTED", error_code, last_error=error_code)
            return "dead_lettered_exhausted"
        delay = self._retry_policy.delay_seconds(message.attempts, self._rng)
        next_attempt_at = self._clock.now() + timedelta(seconds=delay)
        updated = self._store.record_retry(
            message.id,
            lease.owner,
            lease.epoch,
            next_attempt_at,
            error_code,
            self._clock.now(),
        )
        if updated:
            self._metrics.increment("inbox_retried_total")
            self._logger.warning(
                "event_inbox_retry_scheduled",
                inbox_id=str(message.id),
                consumer=self._consumer_name,
                event_id=str(message.envelope.event_id),
                attempt=message.attempts,
                error_code=error_code,
                delay_seconds=round(delay, 3),
            )
            return "retry_scheduled"
        self._metrics.increment("inbox_lease_lost_total")
        self._logger.warning(
            "event_inbox_retry_lease_lost",
            inbox_id=str(message.id),
            consumer=self._consumer_name,
            event_id=str(message.envelope.event_id),
        )
        return "lease_lost"

    def _finish_dead_letter(
        self,
        message: InboxMessage,
        lease: LeaseContext,
        failure_code: str,
        failure_message: str,
        *,
        last_error: str | None = None,
    ) -> None:
        sanitized_message = failure_message[:500]
        updated = self._store.dead_letter(
            message.id,
            lease.owner,
            lease.epoch,
            failure_code,
            sanitized_message,
            self._clock.now(),
        )
        if updated:
            self._metrics.increment("inbox_dead_lettered_total")
            self._logger.warning(
                "event_inbox_dead_lettered",
                inbox_id=str(message.id),
                consumer=self._consumer_name,
                event_id=str(message.envelope.event_id),
                failure_code=failure_code,
                attempts=message.attempts,
                last_error=last_error,
            )
        else:
            self._metrics.increment("inbox_lease_lost_total")
            self._logger.warning(
                "event_inbox_dead_letter_lease_lost",
                inbox_id=str(message.id),
                consumer=self._consumer_name,
                event_id=str(message.envelope.event_id),
            )
