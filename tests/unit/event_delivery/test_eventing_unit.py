from __future__ import annotations

import logging
import random
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from observability_support import RecordingTracer
from specflow.event_delivery.adapters.observability import (
    InMemoryMetricsCollector,
    JsonDeliveryLogger,
    OpenTelemetryTracer,
)
from specflow.event_delivery.adapters.subscriptions import StaticSubscriptionRegistry
from specflow.event_delivery.application.contracts import (
    ENVELOPE_VERSION,
    EventEnvelope,
    InboxMessage,
    InboxStatus,
    LeaseContext,
    LeaseLostError,
    PermanentMessageError,
    RetryPolicy,
    Subscription,
    TransientMessageError,
)
from specflow.event_delivery.application.inbox_worker import InboxWorker
from specflow.event_delivery.application.maintenance import EventDeliveryMaintenanceService
from specflow.event_delivery.application.ports import RecoveryReport, RelayFailureOutcome, ReplayResult
from specflow.event_delivery.application.relay import OutboxRelay
from specflow.shared.tracing import NoOpTracer, span_attributes
from support import RecordingLogger

NOW = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)


class _FixedClock:
    def now(self) -> datetime:
        return NOW


def _envelope(event_type: str = "WorkflowRequested", event_id: UUID | None = None) -> EventEnvelope:
    eid = event_id or uuid4()
    return EventEnvelope(
        envelope_version=ENVELOPE_VERSION,
        source_module="github_integration",
        event_id=eid,
        event_type=event_type,
        schema_version="1",
        occurred_at=NOW,
        aggregate_type="issue_intake",
        aggregate_id=uuid4(),
        idempotency_key=f"idem-{eid}",
        correlation_id="corr-1",
        payload={"key": "value"},
    )


def _inbox_message(*, attempts: int = 1, max_attempts: int = 3) -> InboxMessage:
    return InboxMessage(
        id=uuid4(),
        consumer_name="workflow",
        envelope=_envelope(),
        status=InboxStatus.PROCESSING,
        attempts=attempts,
        max_attempts=max_attempts,
        received_at=NOW,
        next_attempt_at=NOW,
        lease_owner="worker-1",
        lease_epoch=1,
        lease_expires_at=NOW + timedelta(seconds=30),
    )


def test_retry_policy_is_bounded_exponential_and_seeded() -> None:
    policy = RetryPolicy(base_seconds=1.0, cap_seconds=10.0, max_attempts=5, jitter_ratio=0.2)
    first = policy.delay_seconds(1, random.Random(42))
    assert first == policy.delay_seconds(1, random.Random(42))
    assert 0.8 <= first <= 1.2
    second = policy.delay_seconds(2, random.Random(42))
    assert 1.6 <= second <= 2.4
    capped = policy.delay_seconds(10, random.Random(1))
    assert 8.0 <= capped <= 12.0
    with pytest.raises(ValueError):
        RetryPolicy(base_seconds=5.0, cap_seconds=1.0)
    with pytest.raises(ValueError):
        RetryPolicy(jitter_ratio=1.5)


def test_envelope_rejects_invalid_fields() -> None:
    with pytest.raises(ValueError):
        EventEnvelope(
            envelope_version="2",
            source_module="m",
            event_id=uuid4(),
            event_type="E",
            schema_version="1",
            occurred_at=NOW,
            aggregate_type="a",
            aggregate_id=uuid4(),
            idempotency_key="k",
            correlation_id="c",
            payload={},
        )
    with pytest.raises(ValueError):
        _envelope().__class__(
            envelope_version=ENVELOPE_VERSION,
            source_module="m",
            event_id=uuid4(),
            event_type="E",
            schema_version="1",
            occurred_at=NOW,
            aggregate_type="a",
            aggregate_id=uuid4(),
            idempotency_key="k",
            correlation_id="",
            payload={},
        )


def test_static_subscription_registry_supports_exact_wildcard_and_dedup() -> None:
    registry = StaticSubscriptionRegistry()
    registry.register("github_integration", "WorkflowRequested", Subscription("workflow", 5))
    registry.register("github_integration", "*", Subscription("audit", 2))
    registry.register("*", "*", Subscription("all", 1))
    assert {s.consumer_name for s in registry.subscriptions_for("github_integration", "WorkflowRequested")} == {
        "workflow",
        "audit",
        "all",
    }
    registry.register("github_integration", "WorkflowRequested", Subscription("workflow", 7))
    subs = registry.subscriptions_for("github_integration", "WorkflowRequested")
    workflow_sub = next(s for s in subs if s.consumer_name == "workflow")
    assert workflow_sub.max_attempts == 7
    assert len([s for s in subs if s.consumer_name == "workflow"]) == 1


class _FakeSource:
    def __init__(self, envelopes: list[EventEnvelope], *, module: str = "github_integration") -> None:
        self.source_module = module
        self._envelopes = list(envelopes)
        self.published: list[UUID] = []
        self.fail_claim = False

    def claim_one_unpublished(self, now: datetime, *, max_attempts: int | None = None) -> EventEnvelope | None:
        _ = max_attempts
        if self.fail_claim:
            raise RuntimeError("claim failure")
        for envelope in self._envelopes:
            if envelope.event_id not in self.published:
                return envelope
        return None

    def mark_published(self, event_id: UUID, published_at: datetime) -> None:
        self.published.append(event_id)


class _FakeInbox:
    def __init__(
        self,
        shared: dict[tuple[str, str, UUID], InboxMessage],
        *,
        fail: bool = False,
        fail_error: Exception | None = None,
    ) -> None:
        self._shared = shared
        self.fail = fail
        self.fail_error = fail_error
        self.calls = 0

    def insert_if_absent(
        self, consumer_name: str, envelope: EventEnvelope, max_attempts: int, received_at: datetime
    ) -> bool:
        self.calls += 1
        if self.fail_error is not None:
            raise self.fail_error
        if self.fail:
            raise RuntimeError("inbox insert failure")
        key = (consumer_name, envelope.source_module, envelope.event_id)
        if key in self._shared:
            return False
        self._shared[key] = _inbox_message()
        return True


class _FakeRelayFactory:
    def __init__(
        self,
        sources: list[_FakeSource],
        *,
        inbox_fail: bool = False,
        inbox_error: Exception | None = None,
        max_attempts: int = 5,
        permanent: bool = False,
    ) -> None:
        self.sources = sources
        self.inbox_fail = inbox_fail
        self.inbox_error = inbox_error
        self.max_attempts = max_attempts
        self.permanent = permanent
        self.inbox_rows: dict[tuple[str, str, UUID], InboxMessage] = {}
        self.relay_failures: list[tuple[str, UUID, bool]] = []
        self.dead_letter_calls: list[tuple[UUID, int, str]] = []
        self.commits = 0
        self.rollbacks = 0
        self.attempt_counts: dict[tuple[str, UUID], int] = {}
        self.not_due: set[UUID] = set()

    def create(self) -> Any:
        factory = self

        class _UoW:
            def begin(self) -> None:
                self.sources = factory.sources
                self.inbox = _FakeInbox(
                    factory.inbox_rows,
                    fail=factory.inbox_fail,
                    fail_error=factory.inbox_error,
                )
                self._failure_recorded: list[tuple[str, UUID, bool]] = []
                self._dead_letter_calls: list[tuple[UUID, int, str]] = []

            def commit(self) -> None:
                factory.commits += 1
                factory.relay_failures.extend(self._failure_recorded)
                factory.dead_letter_calls.extend(self._dead_letter_calls)

            def rollback(self) -> None:
                factory.rollbacks += 1

            def record_relay_failure(
                self,
                source_module: str,
                event_id: UUID,
                now: datetime,
                max_attempts: int,
                *,
                permanent: bool = False,
            ) -> RelayFailureOutcome:
                self._failure_recorded.append((source_module, event_id, permanent))
                attempts = factory.attempt_counts.get((source_module, event_id), 0) + 1
                factory.attempt_counts[(source_module, event_id)] = attempts
                exhausted = permanent or attempts >= max_attempts
                if permanent:
                    error_code = "RELAY_PERMANENT_ERROR"
                elif exhausted:
                    error_code = "RELAY_RETRIES_EXHAUSTED"
                else:
                    error_code = "RELAY_FAILURE"
                return RelayFailureOutcome(
                    attempts=attempts,
                    exhausted=exhausted,
                    next_attempt_at=now,
                    error_code=error_code,
                )

            def relay_attempt_is_due(
                self,
                source_module: str,
                event_id: UUID,
                now: datetime,
                max_attempts: int | None = None,
            ) -> bool:
                _ = (source_module, now, max_attempts)
                return event_id not in factory.not_due

            def dead_letter_relay_event(
                self,
                envelope: EventEnvelope,
                subscriptions: Any,
                failure_code: str,
                failure_message: str,
                attempts: int,
                now: datetime,
            ) -> int:
                _ = (failure_message, now)
                count = len(subscriptions)
                self._dead_letter_calls.append((envelope.event_id, attempts, failure_code))
                return count

        return _UoW()


def test_relay_delivers_once_marks_published_and_ignores_duplicates() -> None:
    event = _envelope()
    source = _FakeSource([event])
    factory = _FakeRelayFactory([source])
    registry = StaticSubscriptionRegistry({("github_integration", "WorkflowRequested"): (Subscription("workflow"),)})
    metrics = InMemoryMetricsCollector()
    relay = OutboxRelay(
        uow_factory=factory,
        subscriptions=registry,
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=metrics,
    )
    stats = relay.run_once()
    assert stats.published == 1
    assert stats.inbox_inserted == 1
    assert source.published == [event.event_id]
    assert metrics.counter("outbox_events_published_total") == 1
    # Duplicate delivery (same event already in inbox) is ignored, not duplicated.
    source.published.clear()
    stats2 = relay.run_once()
    assert stats2.duplicates_ignored == 1
    assert len(factory.inbox_rows) == 1


def test_relay_marks_published_without_consumers() -> None:
    event = _envelope("UnsubscribedEvent")
    source = _FakeSource([event])
    factory = _FakeRelayFactory([source])
    relay = OutboxRelay(
        uow_factory=factory,
        subscriptions=StaticSubscriptionRegistry(),
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=InMemoryMetricsCollector(),
    )
    stats = relay.run_once()
    assert stats.published == 1
    assert source.published == [event.event_id]
    assert factory.inbox_rows == {}


def test_relay_failure_rolls_back_and_records_failure() -> None:
    event = _envelope()
    source = _FakeSource([event])
    factory = _FakeRelayFactory([source], inbox_fail=True)
    registry = StaticSubscriptionRegistry({("github_integration", "WorkflowRequested"): (Subscription("workflow"),)})
    relay = OutboxRelay(
        uow_factory=factory,
        subscriptions=registry,
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=InMemoryMetricsCollector(),
    )
    stats = relay.run_once()
    assert stats.failures == 1
    assert stats.published == 0
    assert source.published == []
    assert factory.rollbacks >= 1
    assert factory.relay_failures == [("github_integration", event.event_id, False)]
    assert stats.dead_lettered == 0


class _WorkerStore:
    def __init__(self, message: InboxMessage | None) -> None:
        self.message = message
        self.claimed = False
        self.retries: list[tuple[UUID, str, int, datetime, str, datetime]] = []
        self.dead_letters: list[tuple[UUID, str, int, str, str, datetime]] = []
        self.extensions: list[tuple[UUID, str, int, datetime]] = []

    def claim_next(
        self, consumer_name: str, worker_id: str, now: datetime, lease_ttl_seconds: int
    ) -> InboxMessage | None:
        if self.claimed or self.message is None:
            return None
        self.claimed = True
        return self.message

    def extend_lease(self, message_id: UUID, lease_owner: str, lease_epoch: int, new_expiry: datetime) -> bool:
        self.extensions.append((message_id, lease_owner, lease_epoch, new_expiry))
        return True

    def record_retry(
        self,
        message_id: UUID,
        lease_owner: str,
        lease_epoch: int,
        next_attempt_at: datetime,
        error_code: str,
        now: datetime,
    ) -> bool:
        self.retries.append((message_id, lease_owner, lease_epoch, next_attempt_at, error_code, now))
        return True

    def dead_letter(
        self,
        message_id: UUID,
        lease_owner: str,
        lease_epoch: int,
        failure_code: str,
        failure_message: str,
        now: datetime,
    ) -> bool:
        self.dead_letters.append((message_id, lease_owner, lease_epoch, failure_code, failure_message, now))
        return True


class _Handler:
    def __init__(self, error: Exception | None = None, mark_ok: bool = True) -> None:
        self.error = error
        self.mark_ok = mark_ok
        self.calls = 0
        self.marks: list[tuple[UUID, str, int, datetime]] = []

    def handle(self, message: InboxMessage, lease: LeaseContext) -> None:
        self.calls += 1
        if self.error is not None:
            raise self.error
        self.marks.append((message.id, lease.owner, lease.epoch, NOW))


def _worker(
    store: _WorkerStore,
    handler: _Handler,
    metrics: InMemoryMetricsCollector | None = None,
    tracer: RecordingTracer | None = None,
) -> InboxWorker:
    return InboxWorker(
        store=store,
        handler=handler,
        consumer_name="workflow",
        worker_id="worker-1",
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=metrics or InMemoryMetricsCollector(),
        rng=random.Random(1),
        tracer=tracer,
    )


def test_inbox_worker_successful_processing() -> None:
    message = _inbox_message()
    store = _WorkerStore(message)
    handler = _Handler()
    metrics = InMemoryMetricsCollector()
    assert _worker(store, handler, metrics).run_once() is True
    assert handler.marks == [(message.id, "worker-1", 1, NOW)]
    assert metrics.counter("inbox_processed_total") == 1
    assert store.retries == []
    assert _worker(store, handler, metrics).run_once() is False


def test_inbox_worker_lease_lost_is_ignored_and_measured() -> None:
    store = _WorkerStore(_inbox_message())
    handler = _Handler(LeaseLostError("lost"))
    metrics = InMemoryMetricsCollector()
    assert _worker(store, handler, metrics).run_once() is True
    assert metrics.counter("inbox_lease_lost_total") == 1
    assert store.dead_letters == []
    assert store.retries == []


def test_inbox_worker_permanent_error_goes_to_dead_letter() -> None:
    message = _inbox_message()
    store = _WorkerStore(message)
    handler = _Handler(PermanentMessageError("bad_payload"))
    metrics = InMemoryMetricsCollector()
    assert _worker(store, handler, metrics).run_once() is True
    assert store.retries == []
    assert len(store.dead_letters) == 1
    assert store.dead_letters[0][3] == "PERMANENT_ERROR"
    assert metrics.counter("inbox_dead_lettered_total") == 1


def test_inbox_worker_transient_error_schedules_retry_with_backoff() -> None:
    message = _inbox_message(attempts=1, max_attempts=3)
    store = _WorkerStore(message)
    handler = _Handler(TransientMessageError("transient"))
    metrics = InMemoryMetricsCollector()
    assert _worker(store, handler, metrics).run_once() is True
    assert len(store.retries) == 1
    _, owner, epoch, next_at, error_code, _ = store.retries[0]
    assert (owner, epoch) == ("worker-1", 1)
    assert error_code == "TransientMessageError"
    assert next_at >= NOW
    assert metrics.counter("inbox_retried_total") == 1
    assert store.dead_letters == []


def test_inbox_worker_exhausted_retries_go_to_dead_letter() -> None:
    message = _inbox_message(attempts=3, max_attempts=3)
    store = _WorkerStore(message)
    handler = _Handler(TransientMessageError("transient"))
    metrics = InMemoryMetricsCollector()
    assert _worker(store, handler, metrics).run_once() is True
    assert store.retries == []
    assert len(store.dead_letters) == 1
    assert store.dead_letters[0][3] == "RETRIES_EXHAUSTED"
    assert metrics.counter("inbox_dead_lettered_total") == 1


class _StatsProvider:
    def __init__(self, source_module: str, count: int, age: float | None) -> None:
        self.source_module = source_module
        self._count = count
        self._age = age

    def unpublished_stats(self, now: datetime) -> tuple[int, float | None]:
        return self._count, self._age


class _MaintenanceStore:
    def __init__(self) -> None:
        self.replayed: list[tuple[UUID, str, str, datetime]] = []
        self.rejected: list[tuple[UUID, str, str, str, datetime]] = []
        self.recovery_calls = 0

    def recover_expired_leases(self, now: datetime, retry_policy: RetryPolicy, rng: random.Random) -> RecoveryReport:
        self.recovery_calls += 1
        return RecoveryReport(requeued=2, dead_lettered=1)

    def inbox_counts(self, now: datetime, overdue_seconds: int) -> tuple[int, int, int]:
        return 3, 1, 2

    def count_unresolved_dead_letters(self) -> int:
        return 4

    def count_exhausted_relay_attempts(self, max_attempts: int) -> int:
        return 5

    def record_replay_rejected(
        self,
        dead_letter_id: UUID,
        actor_id: str,
        idempotency_key: str,
        reason_code: str,
        now: datetime,
    ) -> None:
        self.rejected.append((dead_letter_id, actor_id, idempotency_key, reason_code, now))

    def replay_dead_letter(
        self, dead_letter_id: UUID, actor_id: str, idempotency_key: str, now: datetime
    ) -> ReplayResult:
        self.replayed.append((dead_letter_id, actor_id, idempotency_key, now))
        return ReplayResult(
            dead_letter_id=dead_letter_id,
            inbox_message_id=uuid4(),
            replayed=True,
            already_replayed=False,
        )


def test_maintenance_recovery_reconcile_alerts_and_replay_authorization() -> None:
    store = _MaintenanceStore()
    metrics = InMemoryMetricsCollector()
    service = EventDeliveryMaintenanceService(
        store=store,
        outbox_stats=[
            _StatsProvider("github_integration", 2, 1000.0),
            _StatsProvider("specification", 0, None),
        ],
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=metrics,
    )
    recovery = service.recover_expired_leases(NOW)
    assert recovery.requeued == 2
    assert recovery.dead_lettered == 1
    assert store.recovery_calls == 1
    assert metrics.counter("inbox_expired_leases_requeued_total") == 2

    report = service.reconcile(now=NOW, outbox_max_age_seconds=300.0)
    assert report.outbox_unpublished == {"github_integration": 2, "specification": 0}
    assert report.inbox_pending == 3
    assert report.inbox_processing_expired_leases == 1
    assert report.inbox_overdue == 2
    assert report.dead_letters_unresolved == 4
    assert report.relay_attempts_exhausted == 5
    assert "outbox_unpublished_overdue:github_integration" in report.alerts
    assert "inbox_expired_leases_pending_recovery" in report.alerts
    assert "inbox_pending_overdue" in report.alerts
    assert "dead_letters_unresolved" in report.alerts
    assert "relay_attempts_exhausted" in report.alerts

    dead_id = uuid4()
    with pytest.raises(PermissionError):
        service.replay_dead_letter(
            dead_letter_id=dead_id,
            actor_id="agent-1",
            actor_roles=["coding_agent"],
            idempotency_key="replay-1",
            now=NOW,
        )
    result = service.replay_dead_letter(
        dead_letter_id=dead_id,
        actor_id="operator-1",
        actor_roles=["operator"],
        idempotency_key="replay-1",
        now=NOW,
    )
    assert store.rejected == [(dead_id, "agent-1", "replay-1", "unauthorized_actor", NOW)]
    assert result.replayed is True
    assert store.replayed == [(dead_id, "operator-1", "replay-1", NOW)]
    assert metrics.counter("dead_letters_replayed_total") == 1


def test_json_logger_redacts_sensitive_fields(caplog: pytest.LogCaptureFixture) -> None:
    logger = JsonDeliveryLogger("specflow.test.delivery")
    with caplog.at_level(logging.INFO, logger="specflow.test.delivery"):
        logger.info("event_test", event_id="e1", payload={"secret": "x"}, token="abc", correlation_id="corr")
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert '"payload": "[REDACTED]"' in message
    assert '"token": "[REDACTED]"' in message
    assert '"correlation_id": "corr"' in message
    assert "abc" not in message


def test_relay_respects_backoff_before_claiming_and_marks_span() -> None:
    event = _envelope()
    source = _FakeSource([event])
    factory = _FakeRelayFactory([source])
    factory.not_due.add(event.event_id)
    registry = StaticSubscriptionRegistry({("github_integration", "WorkflowRequested"): (Subscription("workflow"),)})
    tracer = RecordingTracer()
    relay = OutboxRelay(
        uow_factory=factory,
        subscriptions=registry,
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=InMemoryMetricsCollector(),
        tracer=tracer,
    )
    stats = relay.run_once()
    assert stats.published == 0
    assert stats.backoff_skipped == 1
    assert source.published == []
    backoff_span = tracer.spans("event.relay")[0]
    assert backoff_span.attributes["outcome"] == "backoff_skipped"
    assert backoff_span.attributes["correlation_id"] == "corr-1"
    assert backoff_span.attributes["event_id"] == str(event.event_id)
    factory.not_due.clear()
    tracer2 = RecordingTracer()
    relay2 = OutboxRelay(
        uow_factory=factory,
        subscriptions=registry,
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=InMemoryMetricsCollector(),
        tracer=tracer2,
    )
    stats2 = relay2.run_once()
    assert stats2.published == 1
    assert tracer2.spans("event.relay")[0].attributes["outcome"] == "published"


def test_relay_exhaustion_and_permanent_errors_dead_letter_and_stop_retrying() -> None:
    event = _envelope()
    source = _FakeSource([event])
    factory = _FakeRelayFactory([source], inbox_fail=True, max_attempts=2)
    registry = StaticSubscriptionRegistry({("github_integration", "WorkflowRequested"): (Subscription("workflow"),)})
    metrics = InMemoryMetricsCollector()
    relay = OutboxRelay(
        uow_factory=factory,
        subscriptions=registry,
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=metrics,
        relay_retry_policy=RetryPolicy(max_attempts=2),
    )
    first = relay.run_once()
    assert first.failures == 1 and first.dead_lettered == 0
    assert factory.dead_letter_calls == []
    assert factory.relay_failures == [("github_integration", event.event_id, False)]
    second = relay.run_once()
    assert second.failures == 1 and second.dead_lettered == 1
    assert factory.dead_letter_calls == [(event.event_id, 2, "RELAY_RETRIES_EXHAUSTED")]
    assert event.event_id in source.published
    assert metrics.counter("outbox_relay_dead_lettered_total") == 1
    third = relay.run_once()
    assert third.published == 0 and third.failures == 0

    permanent_event = _envelope()
    source2 = _FakeSource([permanent_event])
    factory2 = _FakeRelayFactory(
        [source2],
        inbox_error=PermanentMessageError("poison"),
        max_attempts=5,
    )
    relay2 = OutboxRelay(
        uow_factory=factory2,
        subscriptions=registry,
        clock=_FixedClock(),
        logger=RecordingLogger(),  # type: ignore[arg-type]
        metrics=InMemoryMetricsCollector(),
        relay_retry_policy=RetryPolicy(max_attempts=5),
    )
    stats2 = relay2.run_once()
    assert stats2.failures == 1 and stats2.dead_lettered == 1
    assert factory2.dead_letter_calls == [(permanent_event.event_id, 1, "RELAY_PERMANENT_ERROR")]
    assert factory2.relay_failures == [("github_integration", permanent_event.event_id, True)]
    assert permanent_event.event_id in source2.published


def test_inbox_worker_emits_open_telemetry_spans_with_correlation() -> None:
    message = _inbox_message()
    store = _WorkerStore(message)
    handler = _Handler()
    tracer = RecordingTracer()
    assert _worker(store, handler, tracer=tracer).run_once() is True
    claim_span = tracer.spans("event.inbox.claim")[0]
    assert claim_span.attributes["outcome"] == "claimed"
    assert claim_span.attributes["event_id"] == str(message.envelope.event_id)
    assert claim_span.attributes["correlation_id"] == "corr-1"
    assert claim_span.attributes["lease_epoch"] == 1
    consume_span = tracer.spans("event.consume")[0]
    assert consume_span.attributes["outcome"] == "processed"
    assert consume_span.attributes["correlation_id"] == "corr-1"
    assert consume_span.attributes["lease_epoch"] == 1
    assert consume_span.attributes["event_id"] == str(message.envelope.event_id)
    assert all(record.exited for record in tracer.records)


def test_opentelemetry_tracer_is_wired_as_minimal_technical_span() -> None:
    tracer = OpenTelemetryTracer("specflow.test.technical")
    attributes = span_attributes(
        correlation_id="corr-otel",
        event_id="event-otel",
        workflow_run_id="run-otel",
        lease_epoch=2,
    )
    with tracer.start_span("event.relay", attributes) as span:
        span.set_attribute("outcome", "published")
    with NoOpTracer().start_span("event.consume", span_attributes(lease_epoch=1)) as span:
        span.set_attribute("outcome", "processed")
