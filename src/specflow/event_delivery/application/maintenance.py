from __future__ import annotations

import random
from collections.abc import Collection, Sequence
from datetime import datetime
from uuid import UUID

from .contracts import RetryPolicy
from .observability import DeliveryLogger, DeliveryMetrics
from .ports import (
    EventDeliveryMaintenanceStore,
    OutboxStatsProvider,
    ReconciliationReport,
    RecoveryReport,
    ReplayResult,
)

_ALLOWED_REPLAY_ROLES = frozenset({"operator", "maintainer", "system"})


class EventDeliveryMaintenanceService:
    """Recovery, reconciliation et rejeu DLQ opérateur (aucune purge automatique)."""

    def __init__(
        self,
        *,
        store: EventDeliveryMaintenanceStore,
        outbox_stats: Sequence[OutboxStatsProvider],
        logger: DeliveryLogger,
        metrics: DeliveryMetrics,
        retry_policy: RetryPolicy | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._store = store
        self._outbox_stats = outbox_stats
        self._logger = logger
        self._metrics = metrics
        self._retry_policy = retry_policy or RetryPolicy()
        self._rng = rng or random.Random()

    def recover_expired_leases(self, now: datetime) -> RecoveryReport:
        report = self._store.recover_expired_leases(now, self._retry_policy, self._rng)
        if report.requeued:
            self._metrics.increment("inbox_expired_leases_requeued_total", report.requeued)
        if report.dead_lettered:
            self._metrics.increment("inbox_expired_leases_dead_lettered_total", report.dead_lettered)
        self._logger.info(
            "eventing_recovery_completed",
            requeued=report.requeued,
            dead_lettered=report.dead_lettered,
        )
        return report

    def reconcile(
        self,
        *,
        now: datetime,
        outbox_max_age_seconds: float = 300.0,
        inbox_overdue_seconds: int = 300,
    ) -> ReconciliationReport:
        unpublished: dict[str, int] = {}
        ages: dict[str, float | None] = {}
        alerts: list[str] = []
        for provider in self._outbox_stats:
            count, age = provider.unpublished_stats(now)
            unpublished[provider.source_module] = count
            ages[provider.source_module] = age
            if count > 0 and age is not None and age > outbox_max_age_seconds:
                alerts.append(f"outbox_unpublished_overdue:{provider.source_module}")
        pending, expired_leases, overdue = self._store.inbox_counts(now, inbox_overdue_seconds)
        dead_letters = self._store.count_unresolved_dead_letters()
        exhausted_relay = self._store.count_exhausted_relay_attempts(self._retry_policy.max_attempts)
        if expired_leases > 0:
            alerts.append("inbox_expired_leases_pending_recovery")
        if overdue > 0:
            alerts.append("inbox_pending_overdue")
        if dead_letters > 0:
            alerts.append("dead_letters_unresolved")
        if exhausted_relay > 0:
            alerts.append("relay_attempts_exhausted")
        report = ReconciliationReport(
            outbox_unpublished=unpublished,
            outbox_oldest_age_seconds=ages,
            inbox_pending=pending,
            inbox_processing_expired_leases=expired_leases,
            inbox_overdue=overdue,
            dead_letters_unresolved=dead_letters,
            relay_attempts_exhausted=exhausted_relay,
            alerts=tuple(alerts),
        )
        self._metrics.set_gauge("inbox_pending_count", float(pending))
        self._metrics.set_gauge("inbox_expired_leases_count", float(expired_leases))
        self._metrics.set_gauge("inbox_dead_letters_unresolved_count", float(dead_letters))
        for source, count in unpublished.items():
            self._metrics.set_gauge(f"outbox_unpublished_count:{source}", float(count))
            age_value = ages[source]
            if age_value is not None:
                self._metrics.observe_seconds(f"outbox_oldest_unpublished_age_seconds:{source}", age_value)
        for alert in alerts:
            self._logger.warning("eventing_reconciliation_alert", alert=alert)
        return report

    def replay_dead_letter(
        self,
        *,
        dead_letter_id: UUID,
        actor_id: str,
        actor_roles: Collection[str],
        idempotency_key: str,
        now: datetime,
    ) -> ReplayResult:
        if not (set(actor_roles) & _ALLOWED_REPLAY_ROLES):
            self._logger.warning(
                "dead_letter_replay_rejected",
                dead_letter_id=str(dead_letter_id),
                actor_id=actor_id,
                reason_code="unauthorized_actor",
            )
            try:
                self._store.record_replay_rejected(
                    dead_letter_id,
                    actor_id,
                    idempotency_key,
                    "unauthorized_actor",
                    now,
                )
            except Exception as audit_exc:
                self._logger.error(
                    "dead_letter_replay_rejected_audit_error",
                    dead_letter_id=str(dead_letter_id),
                    actor_id=actor_id,
                    error_type=type(audit_exc).__name__,
                )
            raise PermissionError("actor is not authorized to replay dead letters")
        result = self._store.replay_dead_letter(dead_letter_id, actor_id, idempotency_key, now)
        if result.replayed:
            self._metrics.increment("dead_letters_replayed_total")
        self._logger.info(
            "dead_letter_replay_processed",
            dead_letter_id=str(dead_letter_id),
            inbox_message_id=str(result.inbox_message_id),
            actor_id=actor_id,
            replayed=result.replayed,
            already_replayed=result.already_replayed,
        )
        return result
