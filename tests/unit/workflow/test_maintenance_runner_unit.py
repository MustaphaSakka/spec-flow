from __future__ import annotations

import threading
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from specflow.event_delivery.adapters.observability import InMemoryMetricsCollector
from specflow.workflow.bootstrap.maintenance import MaintenanceConfig, MaintenanceRunner
from support import FixedClock, RecordingLogger


class _FakeRelay:
    def __init__(self, *, block: bool = False, fail: bool = False) -> None:
        self.calls = 0
        self.block = block
        self.fail = fail
        self.started = threading.Event()
        self.release = threading.Event()

    def run_once(self, *, max_events_per_source: int = 100) -> Any:
        _ = max_events_per_source
        self.calls += 1
        if self.fail:
            raise RuntimeError("relay down")
        if self.block:
            self.started.set()
            self.release.wait(timeout=5)
        return SimpleNamespace(published=0, failures=0)


class _FakeInboxWorker:
    def __init__(self) -> None:
        self.calls = 0

    def run_once(self) -> bool:
        self.calls += 1
        return False


class _FakeStepService:
    def __init__(self) -> None:
        self.run_calls = 0
        self.recover_calls = 0
        self.duration_calls = 0
        self.reconcile_calls = 0

    def run_once(self) -> bool:
        self.run_calls += 1
        return False

    def recover_expired_steps(self, *, now: datetime | None = None) -> int:
        _ = now
        self.recover_calls += 1
        return 0

    def enforce_expired_durations(self, *, now: datetime | None = None) -> int:
        _ = now
        self.duration_calls += 1
        return 0

    def reconcile_blocked_workflows(
        self, *, now: datetime | None = None, stalled_after_seconds: int = 300
    ) -> list[object]:
        _ = (now, stalled_after_seconds)
        self.reconcile_calls += 1
        return []


class _FakeMaintenance:
    def __init__(self) -> None:
        self.recover_calls = 0
        self.reconcile_calls = 0

    def recover_expired_leases(self, now: datetime) -> Any:
        _ = now
        self.recover_calls += 1
        return SimpleNamespace(requeued=0, dead_lettered=0)

    def reconcile(self, **kwargs: object) -> Any:
        _ = kwargs
        self.reconcile_calls += 1
        return SimpleNamespace(alerts=())


def _runner(
    *,
    relay: _FakeRelay | None = None,
    inbox: _FakeInboxWorker | None = None,
    steps: _FakeStepService | None = None,
    maintenance: _FakeMaintenance | None = None,
    config: MaintenanceConfig | None = None,
    logger: RecordingLogger | None = None,
    metrics: InMemoryMetricsCollector | None = None,
) -> tuple[Any, ...]:
    active_relay = relay or _FakeRelay()
    active_inbox = inbox or _FakeInboxWorker()
    active_steps = steps or _FakeStepService()
    active_maintenance = maintenance or _FakeMaintenance()
    active_logger = logger or RecordingLogger()
    active_metrics = metrics or InMemoryMetricsCollector()
    runner = MaintenanceRunner(
        relay=active_relay,  # type: ignore[arg-type]
        inbox_worker=active_inbox,  # type: ignore[arg-type]
        step_service=active_steps,  # type: ignore[arg-type]
        maintenance=active_maintenance,  # type: ignore[arg-type]
        clock=FixedClock(),
        logger=active_logger,  # type: ignore[arg-type]
        metrics=active_metrics,
        config=config,
    )
    return runner, active_relay, active_inbox, active_steps, active_maintenance, active_logger, active_metrics


def test_maintenance_config_validates_all_intervals_and_bounds() -> None:
    with pytest.raises(ValueError):
        MaintenanceConfig(cycle_interval_seconds=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(recovery_interval_seconds=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(reconciliation_interval_seconds=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(max_events_per_source=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(max_messages_per_cycle=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(max_steps_per_cycle=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(reconcile_outbox_max_age_seconds=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(reconcile_inbox_overdue_seconds=0)
    with pytest.raises(ValueError):
        MaintenanceConfig(reconcile_stalled_after_seconds=0)


def test_maintenance_runner_startup_periodic_cycle_and_clean_stop() -> None:
    config = MaintenanceConfig(
        cycle_interval_seconds=0.01,
        recovery_interval_seconds=0.05,
        reconciliation_interval_seconds=0.05,
    )
    runner, relay, inbox, steps, maintenance, logger, metrics = _runner(config=config)
    runner.start()
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            if relay.calls >= 2 and metrics.counter("maintenance_cycles_total") >= 2:
                break
            time.sleep(0.01)
        assert runner.is_running is True
        assert relay.calls >= 2
        assert inbox.calls >= 2
        assert steps.run_calls >= 2
        assert maintenance.recover_calls >= 1
        assert steps.recover_calls >= 1
        assert steps.duration_calls >= 1
        assert maintenance.reconcile_calls >= 1
        assert steps.reconcile_calls >= 1
    finally:
        runner.stop()
    assert runner.is_running is False
    assert metrics.counter("maintenance_runner_started_total") == 1
    assert metrics.counter("maintenance_runner_stopped_total") == 1
    assert metrics.counter("maintenance_cycles_total") >= 2
    events = [record[1] for record in logger.records]
    assert "maintenance_runner_started" in events
    assert "maintenance_cycle_completed" in events
    assert "maintenance_runner_stopped" in events


def test_maintenance_runner_skips_overlapping_cycles_and_isolates_operation_errors() -> None:
    blocking_relay = _FakeRelay(block=True)
    runner, _relay, _inbox, _steps, _maintenance, _logger, metrics = _runner(relay=blocking_relay)
    thread = threading.Thread(target=lambda: runner.run_once(force_recovery=True, force_reconciliation=True))
    thread.start()
    assert blocking_relay.started.wait(timeout=2)
    skipped = runner.run_once()
    assert skipped.errors == 0
    assert metrics.counter("maintenance_cycle_skipped_locked_total") == 1
    blocking_relay.release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()

    failing_relay = _FakeRelay(fail=True)
    error_logger = RecordingLogger()
    error_metrics = InMemoryMetricsCollector()
    failing_runner, *_ = _runner(relay=failing_relay, logger=error_logger, metrics=error_metrics)
    stats = failing_runner.run_once(force_recovery=True, force_reconciliation=True)
    assert stats.errors == 1
    assert stats.recovery_ran is True
    assert stats.reconciliation_ran is True
    assert error_metrics.counter("maintenance_operation_errors_total:relay") == 1
    errors = [record for record in error_logger.records if record[1] == "maintenance_operation_error"]
    assert len(errors) == 1
    assert errors[0][2]["operation"] == "relay"
