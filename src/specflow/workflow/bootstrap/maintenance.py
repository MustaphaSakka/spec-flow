from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from ...event_delivery.adapters.observability import InMemoryMetricsCollector, JsonDeliveryLogger
from ...event_delivery.application.inbox_worker import InboxWorker
from ...event_delivery.application.maintenance import EventDeliveryMaintenanceService
from ...event_delivery.application.relay import OutboxRelay
from ...shared.clock import Clock
from ..application.step_service import WorkflowStepService


@dataclass(frozen=True, slots=True)
class MaintenanceConfig:
    cycle_interval_seconds: float = 1.0
    recovery_interval_seconds: float = 30.0
    reconciliation_interval_seconds: float = 300.0
    max_events_per_source: int = 100
    max_messages_per_cycle: int = 100
    max_steps_per_cycle: int = 10
    reconcile_outbox_max_age_seconds: float = 300.0
    reconcile_inbox_overdue_seconds: int = 300
    reconcile_stalled_after_seconds: int = 300

    def __post_init__(self) -> None:
        if self.cycle_interval_seconds <= 0:
            raise ValueError("cycle_interval_seconds must be positive")
        if self.recovery_interval_seconds <= 0:
            raise ValueError("recovery_interval_seconds must be positive")
        if self.reconciliation_interval_seconds <= 0:
            raise ValueError("reconciliation_interval_seconds must be positive")
        if self.max_events_per_source <= 0:
            raise ValueError("max_events_per_source must be positive")
        if self.max_messages_per_cycle <= 0:
            raise ValueError("max_messages_per_cycle must be positive")
        if self.max_steps_per_cycle <= 0:
            raise ValueError("max_steps_per_cycle must be positive")
        if self.reconcile_outbox_max_age_seconds <= 0:
            raise ValueError("reconcile_outbox_max_age_seconds must be positive")
        if self.reconcile_inbox_overdue_seconds <= 0:
            raise ValueError("reconcile_inbox_overdue_seconds must be positive")
        if self.reconcile_stalled_after_seconds <= 0:
            raise ValueError("reconcile_stalled_after_seconds must be positive")


@dataclass(slots=True)
class MaintenanceCycleStats:
    relay_published: int = 0
    inbox_processed: int = 0
    step_leases_recovered: int = 0
    steps_processed: int = 0
    recovery_ran: bool = False
    reconciliation_ran: bool = False
    reconciliation_alerts: int = 0
    blocked_workflows: int = 0
    simulated_approvals: int = 0
    approval_bridge_processed: int = 0
    errors: int = 0


class MaintenanceRunner:
    """Boucle de maintenance technique : démarrage, périodicité et arrêt propre.

    Les cycles sont sérialisés par un verrou non bloquant : aucune exécution concurrente
    de relais/consommation/recovery n'est lancée par le runner.
    """

    def __init__(
        self,
        *,
        relay: OutboxRelay,
        inbox_worker: InboxWorker,
        step_service: WorkflowStepService,
        maintenance: EventDeliveryMaintenanceService,
        clock: Clock,
        logger: JsonDeliveryLogger,
        metrics: InMemoryMetricsCollector,
        config: MaintenanceConfig | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        simulated_approvals: Callable[[], int] | None = None,
        extra_inbox_workers: Sequence[InboxWorker] = (),
    ) -> None:
        self._relay = relay
        self._inbox_worker = inbox_worker
        self._step_service = step_service
        self._maintenance = maintenance
        self._clock = clock
        self._logger = logger
        self._metrics = metrics
        self._config = config or MaintenanceConfig()
        self._monotonic = monotonic
        self._simulated_approvals = simulated_approvals
        self._extra_inbox_workers = tuple(extra_inbox_workers)
        self._cycle_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_recovery: float | None = None
        self._last_reconciliation: float | None = None

    @property
    def is_running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    def start(self) -> None:
        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event = threading.Event()
            self._last_recovery = None
            self._last_reconciliation = None
            self._thread = threading.Thread(
                target=self._run_loop,
                name="specflow-maintenance",
                daemon=True,
            )
            self._thread.start()
        self._logger.info("maintenance_runner_started")
        self._metrics.increment("maintenance_runner_started_total")

    def stop(self, *, timeout_seconds: float = 5.0) -> None:
        with self._state_lock:
            thread = self._thread
        self._stop_event.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout_seconds)
            if thread.is_alive():
                self._logger.warning("maintenance_runner_stop_timeout")
        with self._state_lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None
        self._logger.info("maintenance_runner_stopped")
        self._metrics.increment("maintenance_runner_stopped_total")

    def _run_loop(self) -> None:
        try:
            self._safe_cycle(force_recovery=True, force_reconciliation=True)
            while not self._stop_event.is_set():
                self._safe_cycle(force_recovery=False, force_reconciliation=False)
                if self._stop_event.wait(self._config.cycle_interval_seconds):
                    break
        finally:
            self._logger.info("maintenance_runner_loop_exit")

    def _safe_cycle(self, *, force_recovery: bool, force_reconciliation: bool) -> None:
        try:
            self.run_once(force_recovery=force_recovery, force_reconciliation=force_reconciliation)
        except Exception as exc:
            self._metrics.increment("maintenance_loop_errors_total")
            self._logger.error("maintenance_cycle_error", error_type=type(exc).__name__)

    def run_once(
        self,
        *,
        force_recovery: bool = False,
        force_reconciliation: bool = False,
    ) -> MaintenanceCycleStats:
        stats = MaintenanceCycleStats()
        if not self._cycle_lock.acquire(blocking=False):
            self._metrics.increment("maintenance_cycle_skipped_locked_total")
            self._logger.info("maintenance_cycle_skipped_locked")
            return stats
        try:
            self._execute_cycle(
                stats,
                force_recovery=force_recovery,
                force_reconciliation=force_reconciliation,
            )
        finally:
            self._cycle_lock.release()
        self._metrics.increment("maintenance_cycles_total")
        return stats

    def _execute_cycle(
        self,
        stats: MaintenanceCycleStats,
        *,
        force_recovery: bool,
        force_reconciliation: bool,
    ) -> None:
        now = self._clock.now()
        monotonic_now = self._monotonic()
        recovery_due = (
            force_recovery
            or self._last_recovery is None
            or monotonic_now - self._last_recovery >= self._config.recovery_interval_seconds
        )
        reconciliation_due = (
            force_reconciliation
            or self._last_reconciliation is None
            or monotonic_now - self._last_reconciliation >= self._config.reconciliation_interval_seconds
        )

        self._run_operation(
            stats,
            "relay",
            lambda: self._run_relay(stats),
        )
        if recovery_due:
            stats.recovery_ran = True
            self._run_operation(stats, "recovery", lambda: self._run_recovery(stats, now))
            self._last_recovery = monotonic_now
        self._run_operation(stats, "inbox_consume", lambda: self._run_inbox(stats))
        self._run_operation(stats, "approval_bridge_consume", lambda: self._run_extra_inbox(stats))
        self._run_operation(stats, "step_consume", lambda: self._run_steps(stats))
        if self._simulated_approvals is not None:
            self._run_operation(stats, "simulated_approvals", lambda: self._run_simulated_approvals(stats))
        if reconciliation_due:
            stats.reconciliation_ran = True
            self._run_operation(
                stats,
                "reconciliation",
                lambda: self._run_reconciliation(stats, now),
            )
            self._last_reconciliation = monotonic_now
        self._logger.info(
            "maintenance_cycle_completed",
            relay_published=stats.relay_published,
            inbox_processed=stats.inbox_processed,
            approval_bridge_processed=stats.approval_bridge_processed,
            step_leases_recovered=stats.step_leases_recovered,
            steps_processed=stats.steps_processed,
            simulated_approvals=stats.simulated_approvals,
            recovery_ran=stats.recovery_ran,
            reconciliation_ran=stats.reconciliation_ran,
            reconciliation_alerts=stats.reconciliation_alerts,
            blocked_workflows=stats.blocked_workflows,
            errors=stats.errors,
        )

    def _run_operation(self, stats: MaintenanceCycleStats, operation: str, action: Callable[[], None]) -> None:
        try:
            action()
        except Exception as exc:
            stats.errors += 1
            self._metrics.increment(f"maintenance_operation_errors_total:{operation}")
            self._logger.error(
                "maintenance_operation_error",
                operation=operation,
                error_type=type(exc).__name__,
            )

    def _run_relay(self, stats: MaintenanceCycleStats) -> None:
        relay_stats = self._relay.run_once(max_events_per_source=self._config.max_events_per_source)
        stats.relay_published = relay_stats.published

    def _run_inbox(self, stats: MaintenanceCycleStats) -> None:
        for _ in range(self._config.max_messages_per_cycle):
            if not self._inbox_worker.run_once():
                break
            stats.inbox_processed += 1

    def _run_extra_inbox(self, stats: MaintenanceCycleStats) -> None:
        if not self._extra_inbox_workers:
            return
        for worker in self._extra_inbox_workers:
            for _ in range(self._config.max_messages_per_cycle):
                if not worker.run_once():
                    break
                stats.approval_bridge_processed += 1

    def _run_recovery(self, stats: MaintenanceCycleStats, now: datetime) -> None:
        self._maintenance.recover_expired_leases(now)
        stats.step_leases_recovered = self._step_service.recover_expired_steps(now=now)
        self._step_service.enforce_expired_durations(now=now)

    def _run_steps(self, stats: MaintenanceCycleStats) -> None:
        for _ in range(self._config.max_steps_per_cycle):
            if not self._step_service.run_once():
                break
            stats.steps_processed += 1

    def _run_simulated_approvals(self, stats: MaintenanceCycleStats) -> None:
        if self._simulated_approvals is not None:
            stats.simulated_approvals = int(self._simulated_approvals())

    def _run_reconciliation(self, stats: MaintenanceCycleStats, now: datetime) -> None:
        report = self._maintenance.reconcile(
            now=now,
            outbox_max_age_seconds=self._config.reconcile_outbox_max_age_seconds,
            inbox_overdue_seconds=self._config.reconcile_inbox_overdue_seconds,
        )
        blocked = self._step_service.reconcile_blocked_workflows(
            now=now,
            stalled_after_seconds=self._config.reconcile_stalled_after_seconds,
        )
        stats.reconciliation_alerts = len(report.alerts)
        stats.blocked_workflows = len(blocked)
