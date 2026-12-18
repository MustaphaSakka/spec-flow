from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, select, text
from testcontainers.community.postgres import PostgresContainer

from specflow.agent_execution.adapters.simulated import (
    SimulatedAgentBehavior,
    default_simulated_agents,
)
from specflow.agent_execution.application.runtime import AgentRuntime
from specflow.bootstrap.mvp import (
    MvpRuntime,
    MvpScenarioConfig,
    build_mvp_runtime,
    build_mvp_specification_engine,
    build_persisted_mvp_runtime,
    run_mvp_scenario,
    seed_workflow_requested,
)
from specflow.human_approval.adapters.outbound.identity.local_config import LocalIdentityProvider
from specflow.human_approval.application.contracts import DecideApprovalCommand
from specflow.human_approval.domain.value_objects import DecisionOutcome, OperatorPrincipal
from specflow.shared.ids import Uuid4Generator
from specflow.specification.adapters.outbound.persistence.tables import approval_bindings, external_references
from specflow.workflow.adapters.agent_step_executor import SimulatedAgentStepExecutor
from specflow.workflow.adapters.persistence.tables import (
    outbox_events as workflow_outbox_events,
)
from specflow.workflow.adapters.persistence.tables import workflow_runs as workflow_runs_table
from specflow.workflow.adapters.persistence.tables import (
    workflow_steps,
    workflow_transitions,
)
from specflow.workflow.adapters.sdd_client import SpecificationEngineSddPort
from specflow.workflow.application.contracts import (
    CallerModel,
    CancelWorkflowCommand,
    StepExecutionRequest,
    StepExecutionResult,
    StepExecutorOutcome,
)
from specflow.workflow.application.errors import UnauthorizedWorkflowActorError
from specflow.workflow.application.ports import StepExecutorPort

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)


class MutableClock:
    def __init__(self, now: datetime = START) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine", driver="psycopg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="module")
def migrated_engine(postgres_url: str) -> Iterator[Engine]:
    config = _alembic_config(postgres_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(postgres_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_engine(migrated_engine: Engine) -> Iterator[Engine]:
    tables = (
        "eventing.audit_log, eventing.replay_commands, eventing.relay_attempts, eventing.subscriptions, "
        "eventing.dead_letters, eventing.inbox_messages, "
        "workflow.artifact_scope_index, workflow.outbox_events, workflow.workflow_commands, "
        "workflow.workflow_transitions, workflow.step_attempts, workflow.workflow_steps, workflow.workflow_runs, "
        "specification.audit_log, specification.sdd_commands, specification.sdd_events, "
        "specification.outbox_events, specification.trace_elements, specification.trace_links, "
        "specification.external_references, specification.validation_findings, "
        "specification.validation_reports, specification.approval_bindings, "
        "specification.artifact_versions, specification.artifacts, specification.scopes, "
        "specification.validation_rule_sets, specification.artifact_profiles, "
        "specification.artifact_type_definitions, github_integration.outbox_events, "
        "approval.outbox_events, approval.approval_commands, approval.approval_history, "
        "approval.approval_decisions, approval.approval_requests"
    )
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
    yield migrated_engine


def _count(db_engine: Engine, table: Any) -> int:
    with db_engine.connect() as connection:
        return int(connection.execute(select(func.count()).select_from(table)).scalar_one())


def _rows(db_engine: Engine, statement: Any) -> list[Any]:
    with db_engine.connect() as connection:
        return list(connection.execute(statement).all())


def _spec_and_gateway(db_engine: Engine, tmp_path: Path, clock: MutableClock) -> tuple[Any, Any]:
    return build_mvp_specification_engine(
        db_engine,
        content_store_path=tmp_path / "content",
        clock=clock,
        approval_gateway=None,
        id_generator=Uuid4Generator(),
    )


def _run_cycles_until(
    mvp: Any,
    db_engine: Engine,
    *,
    repository_id: int,
    issue_number: int,
    predicate: Any,
    max_cycles: int = 100,
) -> Any:
    last_view = None
    for _ in range(max_cycles):
        mvp.runtime.maintenance_runner.run_once()
        last_view = mvp.runtime.orchestrator.get_latest_workflow_for_issue(repository_id, issue_number)
        if last_view is not None and predicate(last_view):
            return last_view
    state = last_view.state if last_view is not None else "NO_WORKFLOW"
    raise AssertionError(f"condition not reached in {max_cycles} cycles (state={state})")


def test_mvp_scenario_full_pipeline_from_issue_to_completed_pull_request(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    result = run_mvp_scenario(
        engine=db_engine,
        specification_engine=specification_engine,
        approval_gateway=gateway,
        clock=clock,
        repository_id=101,
        issue_number=42,
        correlation_id="corr-mvp-e2e",
        config=MvpScenarioConfig(simulated_approvals_enabled=True),
        max_cycles=100,
    )
    view = result.workflow
    assert view.state == "COMPLETED"
    assert view.terminal_reason == "pull_request_created"
    assert view.terminal_at is not None
    assert view.cycle == 1
    assert view.iteration_counts == {}
    assert sorted(step.step_name for step in view.steps) == sorted(
        ["analyze", "specify", "architect", "plan", "implement", "test", "review", "create_pr"]
    )
    assert len(view.steps) == 8
    assert all(step.state == "SUCCEEDED" for step in view.steps)
    assert all(attempt.status == "SUCCEEDED" for step in view.steps for attempt in step.attempts)
    assert result.cycles <= 20

    transitions = [
        (str(row[0]), str(row[1]), str(row[2]))
        for row in _rows(
            db_engine,
            select(
                workflow_transitions.c.from_state,
                workflow_transitions.c.to_state,
                workflow_transitions.c.trigger,
            ).where(workflow_transitions.c.workflow_run_id == view.id),
        )
    ]
    assert ("ANALYZING", "SPECIFYING", "ArtifactValidated") in transitions
    assert ("SPECIFYING", "AWAITING_SPEC_APPROVAL", "ArtifactValidated") in transitions
    assert ("AWAITING_SPEC_APPROVAL", "ARCHITECTING", "ArtifactApproved") in transitions
    assert ("ARCHITECTING", "PLANNING", "ArtifactValidated") in transitions
    assert ("PLANNING", "AWAITING_PLAN_APPROVAL", "ArtifactValidated") in transitions
    assert ("AWAITING_PLAN_APPROVAL", "IMPLEMENTING", "ArtifactApproved") in transitions
    assert ("IMPLEMENTING", "TESTING", "CodeChangeProduced") in transitions
    assert ("TESTING", "REVIEWING", "TestsExecuted") in transitions
    assert ("REVIEWING", "AWAITING_PR_APPROVAL", "ReviewCompleted") in transitions
    assert ("AWAITING_PR_APPROVAL", "CREATING_PR", "ApprovalGranted") in transitions
    assert ("CREATING_PR", "COMPLETED", "PullRequestCreated") in transitions
    assert not any(row[1] == "ESCALATED" for row in transitions)

    outbox = [
        str(row[0])
        for row in _rows(
            db_engine,
            select(workflow_outbox_events.c.event_type).where(workflow_outbox_events.c.aggregate_id == view.id),
        )
    ]
    assert "WorkflowCompleted" in outbox
    assert "WorkflowSuspended" in outbox
    assert "WorkflowResumed" in outbox
    assert outbox.count("StepScheduled") == 8

    snapshots = specification_engine.list_artifacts(view.scope_id)
    statuses_by_type: dict[str, set[str]] = {}
    for snapshot in snapshots:
        latest = max(snapshot.versions, key=lambda version: version.version_number)
        statuses_by_type.setdefault(snapshot.artifact_type, set()).add(latest.status)
    assert "VALIDATED" in statuses_by_type["PRD"]
    assert "APPROVED" in statuses_by_type["FUNCTIONAL_SPECIFICATION"]
    assert "VALIDATED" in statuses_by_type["ARCHITECTURE_DOCUMENT"]
    assert "VALIDATED" in statuses_by_type["TECHNICAL_SPECIFICATION"]
    assert "APPROVED" in statuses_by_type["IMPLEMENTATION_PLAN"]
    assert "VALIDATED" in statuses_by_type["TASK"]

    reference_kinds = {str(row[0]) for row in _rows(db_engine, select(external_references.c.kind))}
    assert {"CODE_CHANGE", "TEST", "EVIDENCE"} <= reference_kinds
    assert _count(db_engine, workflow_runs_table) == 1


def test_mvp_spec_and_plan_gates_pause_then_simulated_approval_resumes(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    provider = LocalIdentityProvider(
        {
            "alice": OperatorPrincipal(
                operator_id="alice",
                roles=frozenset({"maintainer"}),
                permissions=frozenset({"approval.read", "approval.decide"}),
            )
        }
    )
    config = MvpScenarioConfig(pr_gate_enabled=False)
    mvp = build_persisted_mvp_runtime(
        engine=db_engine,
        content_store_path=tmp_path / "persisted-content",
        identity_provider=provider,
        config=config,
        clock=clock,
        auto_start_maintenance=False,
    )
    seed_workflow_requested(db_engine, clock.now(), repository_id=101, issue_number=50, correlation_id="corr-gates")
    spec_view = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=101,
        issue_number=50,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    assert spec_view.state == "AWAITING_SPEC_APPROVAL"
    assert [step for step in spec_view.steps if step.state in ("PENDING", "LEASED")] == []
    assert mvp.human_approval is not None
    pending_spec = mvp.human_approval.list_pending_requests("alice")
    assert len(pending_spec) == 1 and pending_spec[0].gate_type.value == "SPEC"
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=pending_spec[0].id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="spec ok",
            idempotency_key="mvp1-spec-approval",
        )
    )

    plan_view = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=101,
        issue_number=50,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    assert plan_view.state == "AWAITING_PLAN_APPROVAL"
    pending_plan = mvp.human_approval.list_pending_requests("alice")
    assert len(pending_plan) == 1 and pending_plan[0].gate_type.value == "PLAN"
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=pending_plan[0].id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="plan ok",
            idempotency_key="mvp1-plan-approval",
        )
    )

    completed = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=101,
        issue_number=50,
        predicate=lambda view: view.state == "COMPLETED",
    )
    assert completed.state == "COMPLETED"
    transitions = [
        (str(row[0]), str(row[1]), str(row[2]))
        for row in _rows(
            db_engine,
            select(
                workflow_transitions.c.from_state,
                workflow_transitions.c.to_state,
                workflow_transitions.c.trigger,
            ).where(workflow_transitions.c.workflow_run_id == completed.id),
        )
    ]
    assert ("AWAITING_SPEC_APPROVAL", "ARCHITECTING", "ArtifactApproved") in transitions
    assert ("AWAITING_PLAN_APPROVAL", "IMPLEMENTING", "ArtifactApproved") in transitions
    assert not any(row[0] == "AWAITING_PR_APPROVAL" for row in transitions)
    bindings = _rows(db_engine, select(approval_bindings.c.approver_id, approval_bindings.c.decision))
    assert len(bindings) == 2
    assert {str(row.approver_id) for row in bindings} == {"alice"}
    assert {str(row.decision) for row in bindings} == {"APPROVED"}
    suspended_events = _rows(
        db_engine,
        select(workflow_outbox_events.c.event_type).where(
            workflow_outbox_events.c.aggregate_id == completed.id,
            workflow_outbox_events.c.event_type == "WorkflowSuspended",
        ),
    )
    assert len(suspended_events) == 2


def test_mvp_pr_gate_enabled_and_disabled_configuration(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    spec_enabled, gateway_enabled = _spec_and_gateway(db_engine, tmp_path / "enabled", clock)
    enabled = run_mvp_scenario(
        engine=db_engine,
        specification_engine=spec_enabled,
        approval_gateway=gateway_enabled,
        clock=clock,
        repository_id=102,
        issue_number=1,
        correlation_id="corr-pr-enabled",
        config=MvpScenarioConfig(pr_gate_enabled=True, simulated_approvals_enabled=True),
        max_cycles=100,
    )
    assert enabled.workflow.state == "COMPLETED"
    enabled_transitions = [
        (str(row[0]), str(row[1]))
        for row in _rows(
            db_engine,
            select(workflow_transitions.c.from_state, workflow_transitions.c.to_state).where(
                workflow_transitions.c.workflow_run_id == enabled.workflow.id
            ),
        )
    ]
    assert ("REVIEWING", "AWAITING_PR_APPROVAL") in enabled_transitions
    assert ("AWAITING_PR_APPROVAL", "CREATING_PR") in enabled_transitions

    with db_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE TABLE eventing.inbox_messages, workflow.workflow_runs, "
                "workflow.workflow_steps, workflow.step_attempts, workflow.workflow_transitions, "
                "workflow.outbox_events RESTART IDENTITY CASCADE"
            )
        )
    clock2 = MutableClock()
    spec_disabled, gateway_disabled = _spec_and_gateway(db_engine, tmp_path / "disabled", clock2)
    disabled = run_mvp_scenario(
        engine=db_engine,
        specification_engine=spec_disabled,
        approval_gateway=gateway_disabled,
        clock=clock2,
        repository_id=102,
        issue_number=2,
        correlation_id="corr-pr-disabled",
        config=MvpScenarioConfig(pr_gate_enabled=False, simulated_approvals_enabled=True),
        max_cycles=100,
    )
    assert disabled.workflow.state == "COMPLETED"
    disabled_transitions = [
        (str(row[0]), str(row[1]))
        for row in _rows(
            db_engine,
            select(workflow_transitions.c.from_state, workflow_transitions.c.to_state).where(
                workflow_transitions.c.workflow_run_id == disabled.workflow.id
            ),
        )
    ]
    assert not any(row[0] == "AWAITING_PR_APPROVAL" for row in disabled_transitions)
    assert ("REVIEWING", "CREATING_PR") in disabled_transitions


class _WrappingExecutor:
    def __init__(
        self,
        inner: StepExecutorPort,
        *,
        on_enter: Callable[[StepExecutionRequest], None] | None = None,
    ) -> None:
        self.inner = inner
        self._on_enter = on_enter
        self.requests: list[StepExecutionRequest] = []
        self.order: list[str] = []
        self.active = 0
        self.max_active = 0

    def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
        self.requests.append(request)
        self.order.append(request.step_name)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self._on_enter is not None:
                self._on_enter(request)
            return self.inner.execute(request)
        finally:
            self.active -= 1


class _TransientOnceExecutor:
    def __init__(self, inner: StepExecutorPort, *, step_name: str = "analyze", failures: int = 1) -> None:
        self.inner = inner
        self._step_name = step_name
        self._failures = failures
        self.calls = 0

    def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
        if request.step_name == self._step_name and self.calls < self._failures:
            self.calls += 1
            return StepExecutionResult(
                outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                error_code="SDD_UNAVAILABLE",
                error_message="simulated transient outage",
            )
        return self.inner.execute(request)


class _CrashOnceExecutor:
    def __init__(self, inner: StepExecutorPort, *, step_name: str = "analyze") -> None:
        self.inner = inner
        self._step_name = step_name
        self.crashed = False

    def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
        if request.step_name == self._step_name and not self.crashed:
            self.crashed = True
            raise KeyboardInterrupt("simulated process interruption")
        return self.inner.execute(request)


class _FixedOutcomeExecutor:
    def __init__(self, outcome: StepExecutorOutcome, error_code: str) -> None:
        self._outcome = outcome
        self._error_code = error_code

    def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
        return StepExecutionResult(
            outcome=self._outcome,
            error_code=self._error_code,
            feedback=f"simulated {self._outcome.value}",
        )


def _real_simulated_executor(
    specification_engine: Any,
    config: MvpScenarioConfig,
) -> SimulatedAgentStepExecutor:
    agents = default_simulated_agents(
        SimulatedAgentBehavior(
            testing_failures=config.testing_failures,
            review_changes_requested=config.review_changes_requested,
            product_validation_failures=config.product_validation_failures,
        )
    )
    return SimulatedAgentStepExecutor(
        runtime=AgentRuntime(agents),
        sdd=SpecificationEngineSddPort(specification_engine),
    )


def _build_runtime(
    db_engine: Engine,
    specification_engine: Any,
    gateway: Any,
    clock: MutableClock,
    config: MvpScenarioConfig,
    executor: StepExecutorPort | None = None,
) -> MvpRuntime:
    return build_mvp_runtime(
        engine=db_engine,
        specification_engine=specification_engine,
        approval_gateway=gateway,
        config=config,
        clock=clock,
        auto_start_maintenance=False,
        executor=executor,
    )


def _drive_until(
    mvp: MvpRuntime,
    *,
    repository_id: int,
    issue_number: int,
    clock: MutableClock,
    predicate: Callable[[Any], bool],
    max_cycles: int = 150,
    advance_seconds: float = 10.0,
    force_recovery: bool = False,
) -> Any:
    last_view = None
    for _ in range(max_cycles):
        mvp.runtime.maintenance_runner.run_once(force_recovery=force_recovery)
        last_view = mvp.runtime.orchestrator.get_latest_workflow_for_issue(repository_id, issue_number)
        if last_view is not None and predicate(last_view):
            return last_view
        clock.advance(advance_seconds)
    state = last_view.state if last_view is not None else "NO_WORKFLOW"
    raise AssertionError(f"condition not reached in {max_cycles} cycles (state={state})")


def _transition_rows(db_engine: Engine, workflow_id: UUID) -> list[Any]:
    return _rows(
        db_engine,
        select(
            workflow_transitions.c.from_state,
            workflow_transitions.c.to_state,
            workflow_transitions.c.trigger,
            workflow_transitions.c.reason_code,
            workflow_transitions.c.details,
        ).where(workflow_transitions.c.workflow_run_id == workflow_id),
    )


def _artifact_shape(specification_engine: Any, scope_id: UUID) -> list[tuple[str, str, tuple[tuple[str, str], ...]]]:
    snapshots = specification_engine.list_artifacts(scope_id)
    return sorted(
        (
            snapshot.artifact_type,
            str(snapshot.artifact_id),
            tuple(sorted((str(version.version_id), version.status) for version in snapshot.versions)),
        )
        for snapshot in snapshots
    )


def test_mvp_testing_and_review_corrections_loop_with_feedback_then_complete(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(testing_failures=1, review_changes_requested=1, simulated_approvals_enabled=True)
    wrapper = _WrappingExecutor(_real_simulated_executor(specification_engine, config))
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config, executor=wrapper)
    seed_workflow_requested(db_engine, clock.now(), repository_id=103, issue_number=3, correlation_id="corr-loop")
    view = _drive_until(
        mvp,
        repository_id=103,
        issue_number=3,
        clock=clock,
        predicate=lambda item: item.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert view.state == "COMPLETED"
    assert view.iteration_counts == {"correction": 2}
    step_names = [step.step_name for step in view.steps]
    assert step_names.count("implement") == 3
    assert step_names.count("test") == 3
    assert step_names.count("review") == 2
    implement_requests = [request for request in wrapper.requests if request.step_name == "implement"]
    assert [request.attempt for request in implement_requests] == [1, 2, 3]
    assert implement_requests[1].feedback is not None
    assert implement_requests[1].feedback["source"] == "step_correction"
    assert implement_requests[1].feedback["error_code"] == "TESTS_FAILED"
    assert implement_requests[2].feedback is not None
    assert implement_requests[2].feedback["error_code"] == "CHANGES_REQUESTED"
    transitions = _transition_rows(db_engine, view.id)
    pairs = [(str(row.from_state), str(row.to_state), str(row.trigger)) for row in transitions]
    assert ("TESTING", "IMPLEMENTING", "TestsFailed") in pairs
    assert ("REVIEWING", "IMPLEMENTING", "ReviewChangesRequested") in pairs


def test_mvp_correction_limit_default_and_exhaustion_escalates(db_engine: Engine, tmp_path: Path) -> None:
    assert MvpScenarioConfig().max_correction_iterations == 3
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(testing_failures=99, max_correction_iterations=2, simulated_approvals_enabled=True)
    result = run_mvp_scenario(
        engine=db_engine,
        specification_engine=specification_engine,
        approval_gateway=gateway,
        clock=clock,
        repository_id=103,
        issue_number=4,
        correlation_id="corr-exhaust",
        config=config,
        max_cycles=80,
    )
    view = result.workflow
    assert view.state == "ESCALATED"
    assert view.escalation_reason == "ITERATIONS_EXHAUSTED"
    assert view.terminal_reason is None
    assert view.iteration_counts == {"correction": 2}
    assert [step.step_name for step in view.steps].count("implement") == 3
    pairs = [(str(row.from_state), str(row.to_state), str(row.trigger)) for row in _transition_rows(db_engine, view.id)]
    assert ("TESTING", "ESCALATED", "CorrectionExhausted") in pairs
    outbox = [
        str(row[0])
        for row in _rows(
            db_engine,
            select(workflow_outbox_events.c.event_type).where(workflow_outbox_events.c.aggregate_id == view.id),
        )
    ]
    assert "WorkflowEscalated" in outbox
    assert "WorkflowCompleted" not in outbox


def test_mvp_artifact_validation_failure_retries_same_step_and_recovers(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(product_validation_failures=1, simulated_approvals_enabled=True)
    wrapper = _WrappingExecutor(_real_simulated_executor(specification_engine, config))
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config, executor=wrapper)
    seed_workflow_requested(db_engine, clock.now(), repository_id=103, issue_number=5, correlation_id="corr-artifact")
    view = _drive_until(
        mvp,
        repository_id=103,
        issue_number=5,
        clock=clock,
        predicate=lambda item: item.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert view.state == "COMPLETED"
    assert view.iteration_counts == {"correction": 1}
    analyze_steps = [step for step in view.steps if step.step_name == "analyze"]
    assert len(analyze_steps) == 2
    analyze_requests = [request for request in wrapper.requests if request.step_name == "analyze"]
    assert [request.attempt for request in analyze_requests] == [1, 2]
    assert analyze_requests[1].feedback is not None
    assert analyze_requests[1].feedback["error_code"] == "ARTIFACT_VALIDATION_FAILED"
    prd_artifacts = [
        snapshot for snapshot in specification_engine.list_artifacts(view.scope_id) if snapshot.artifact_type == "PRD"
    ]
    assert len(prd_artifacts) == 1
    assert len(prd_artifacts[0].versions) >= 2
    assert max(prd_artifacts[0].versions, key=lambda version: version.version_number).status == "VALIDATED"
    correction_transitions = [
        row for row in _transition_rows(db_engine, view.id) if str(row.trigger) == "CorrectionScheduled"
    ]
    assert correction_transitions
    first = correction_transitions[0]
    assert (str(first.from_state), str(first.to_state)) == ("ANALYZING", "ANALYZING")
    assert first.details["feedback"]["error_code"] == "ARTIFACT_VALIDATION_FAILED"


def test_mvp_simulated_spec_plan_and_pr_rejections_correct_then_complete(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(
        spec_rejections=1,
        plan_rejections=1,
        pr_rejections=1,
        max_correction_iterations=3,
        simulated_approvals_enabled=True,
    )
    result = run_mvp_scenario(
        engine=db_engine,
        specification_engine=specification_engine,
        approval_gateway=gateway,
        clock=clock,
        repository_id=104,
        issue_number=1,
        correlation_id="corr-rejections",
        config=config,
        max_cycles=150,
    )
    view = result.workflow
    assert view.state == "COMPLETED"
    assert view.iteration_counts == {"correction": 3}
    pairs = [(str(row.from_state), str(row.to_state), str(row.trigger)) for row in _transition_rows(db_engine, view.id)]
    assert ("AWAITING_SPEC_APPROVAL", "SPECIFYING", "ApprovalRejected") in pairs
    assert ("AWAITING_PLAN_APPROVAL", "PLANNING", "ApprovalRejected") in pairs
    assert ("AWAITING_PR_APPROVAL", "IMPLEMENTING", "ApprovalRejected") in pairs
    assert ("AWAITING_PR_APPROVAL", "CREATING_PR", "ApprovalGranted") in pairs
    step_names = [step.step_name for step in view.steps]
    assert step_names.count("specify") == 2
    assert step_names.count("plan") == 2
    assert step_names.count("implement") == 2
    assert step_names.count("create_pr") == 1
    snapshots = {snapshot.artifact_type: snapshot for snapshot in specification_engine.list_artifacts(view.scope_id)}
    assert len(snapshots["FUNCTIONAL_SPECIFICATION"].versions) >= 2
    assert len(snapshots["IMPLEMENTATION_PLAN"].versions) >= 2


def test_mvp_simulated_gate_rejection_exhaustion_escalates(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(spec_rejections=99, max_correction_iterations=1, simulated_approvals_enabled=True)
    result = run_mvp_scenario(
        engine=db_engine,
        specification_engine=specification_engine,
        approval_gateway=gateway,
        clock=clock,
        repository_id=104,
        issue_number=2,
        correlation_id="corr-rejection-exhaust",
        config=config,
        max_cycles=80,
    )
    view = result.workflow
    assert view.state == "ESCALATED"
    assert view.escalation_reason == "ITERATIONS_EXHAUSTED"
    assert view.iteration_counts == {"correction": 1}
    pairs = [(str(row.from_state), str(row.to_state), str(row.trigger)) for row in _transition_rows(db_engine, view.id)]
    assert ("AWAITING_SPEC_APPROVAL", "ESCALATED", "ApprovalRejected") in pairs


def test_mvp_agents_and_system_cannot_authorize_human_decisions(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(simulated_approvals_enabled=False)
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config)
    seed_workflow_requested(db_engine, clock.now(), repository_id=104, issue_number=3, correlation_id="corr-auth")
    paused = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=104,
        issue_number=3,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    orchestrator = mvp.runtime.orchestrator
    agent_caller = CallerModel(kind="AGENT", role="specification_agent", actor_id="agent-1")
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.cancel_workflow(
            CancelWorkflowCommand(
                workflow_id=paused.id,
                reason="agent decision",
                caller=agent_caller,
                idempotency_key="mvp-agent-cancel",
            )
        )
    system_caller = CallerModel(kind="SYSTEM", role="system", actor_id="system-1")
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.cancel_workflow(
            CancelWorkflowCommand(
                workflow_id=paused.id,
                reason="system decision",
                caller=system_caller,
                idempotency_key="mvp-system-cancel",
            )
        )
    unchanged = orchestrator.get_workflow(paused.id)
    assert unchanged.state == "AWAITING_SPEC_APPROVAL"
    assert unchanged.terminal_at is None


def test_mvp_execution_is_strictly_sequential_one_active_agent_at_a_time(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(pr_gate_enabled=False, simulated_approvals_enabled=True)
    active_counts: list[int] = []

    def assert_single_active(request: StepExecutionRequest) -> None:
        with db_engine.connect() as connection:
            count = connection.execute(
                select(func.count())
                .select_from(workflow_steps)
                .where(
                    workflow_steps.c.workflow_run_id == request.workflow_run_id,
                    workflow_steps.c.state.in_(("PENDING", "LEASED")),
                )
            ).scalar_one()
        active_counts.append(int(count))

    wrapper = _WrappingExecutor(
        _real_simulated_executor(specification_engine, config),
        on_enter=assert_single_active,
    )
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config, executor=wrapper)
    seed_workflow_requested(db_engine, clock.now(), repository_id=105, issue_number=1, correlation_id="corr-seq")
    view = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=105,
        issue_number=1,
        predicate=lambda item: item.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert view.state == "COMPLETED"
    assert wrapper.max_active == 1
    assert active_counts and all(count == 1 for count in active_counts)
    assert wrapper.order == ["analyze", "specify", "architect", "plan", "implement", "test", "review", "create_pr"]


def test_mvp_duplicate_request_and_step_replay_are_idempotent(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(pr_gate_enabled=False, simulated_approvals_enabled=True)
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config)
    seed_workflow_requested(
        db_engine,
        clock.now(),
        repository_id=105,
        issue_number=2,
        idempotency_key="mvp-duplicate-request",
        correlation_id="corr-duplicate",
        event_id=uuid4(),
    )
    seed_workflow_requested(
        db_engine,
        clock.now(),
        repository_id=105,
        issue_number=2,
        idempotency_key="mvp-duplicate-request",
        correlation_id="corr-duplicate",
        event_id=uuid4(),
    )
    view = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=105,
        issue_number=2,
        predicate=lambda item: item.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert view.state == "COMPLETED"
    assert _count(db_engine, workflow_runs_table) == 1
    analyze_step = next(step for step in view.steps if step.step_name == "analyze")
    request = StepExecutionRequest(
        workflow_run_id=view.id,
        step_id=analyze_step.id,
        step_name="analyze",
        attempt=analyze_step.attempt,
        lease_epoch=analyze_step.lease_epoch,
        correlation_id=view.correlation_id,
        scope_id=view.scope_id,
        repository_id=view.repository_id,
        issue_number=view.issue_number,
        workflow_state="ANALYZING",
    )
    shape_before = _artifact_shape(specification_engine, view.scope_id)
    refs_before = _rows(db_engine, select(external_references.c.id))
    first = mvp.step_executor.execute(request)
    second = mvp.step_executor.execute(request)
    assert first.outcome is StepExecutorOutcome.SUCCEEDED
    assert second.outcome is StepExecutorOutcome.SUCCEEDED
    assert first.artifacts == second.artifacts
    assert _artifact_shape(specification_engine, view.scope_id) == shape_before
    assert len(_rows(db_engine, select(external_references.c.id))) == len(refs_before)
    mvp.runtime.maintenance_runner.run_once()
    assert _count(db_engine, workflow_runs_table) == 1
    assert _artifact_shape(specification_engine, view.scope_id) == shape_before


def test_mvp_transient_executor_error_retries_then_completes(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(max_attempts_per_step=3, pr_gate_enabled=False, simulated_approvals_enabled=True)
    wrapper = _TransientOnceExecutor(_real_simulated_executor(specification_engine, config))
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config, executor=wrapper)
    seed_workflow_requested(db_engine, clock.now(), repository_id=106, issue_number=1, correlation_id="corr-retry")
    view = _drive_until(
        mvp,
        repository_id=106,
        issue_number=1,
        clock=clock,
        predicate=lambda item: item.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert view.state == "COMPLETED"
    analyze_step = next(step for step in view.steps if step.step_name == "analyze")
    assert len(analyze_step.attempts) == 2
    assert analyze_step.attempts[0].status == "FAILED"
    assert analyze_step.attempts[0].last_error_code == "SDD_UNAVAILABLE"
    assert analyze_step.attempts[1].status == "SUCCEEDED"
    assert analyze_step.state == "SUCCEEDED"


def test_mvp_interrupted_leased_step_recovers_after_lease_expiry(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(step_lease_ttl_seconds=30, pr_gate_enabled=False, simulated_approvals_enabled=True)
    wrapper = _CrashOnceExecutor(_real_simulated_executor(specification_engine, config))
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config, executor=wrapper)
    seed_workflow_requested(db_engine, clock.now(), repository_id=106, issue_number=2, correlation_id="corr-crash")
    with pytest.raises(KeyboardInterrupt):
        mvp.runtime.maintenance_runner.run_once()
    leased_view = mvp.runtime.orchestrator.get_latest_workflow_for_issue(106, 2)
    assert leased_view is not None
    analyze_step = next(step for step in leased_view.steps if step.step_name == "analyze")
    assert analyze_step.state == "LEASED"
    assert analyze_step.lease_epoch == 1
    assert analyze_step.attempts[0].status == "LEASED"
    clock.advance(31)
    recovery_stats = mvp.runtime.maintenance_runner.run_once(force_recovery=True)
    assert recovery_stats.step_leases_recovered == 1
    view = _drive_until(
        mvp,
        repository_id=106,
        issue_number=2,
        clock=clock,
        predicate=lambda item: item.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert view.state == "COMPLETED"
    recovered_step = next(step for step in view.steps if step.step_name == "analyze")
    assert recovered_step.lease_epoch == 2
    assert [attempt.status for attempt in recovered_step.attempts] == ["FAILED", "SUCCEEDED"]
    assert recovered_step.attempts[0].last_error_code == "LEASE_EXPIRED"


@pytest.mark.parametrize(
    ("outcome", "error_code"),
    [
        (StepExecutorOutcome.NEEDS_CLARIFICATION, "NEEDS_CLARIFICATION"),
        (StepExecutorOutcome.REFUSED, "REFUSED"),
    ],
)
def test_mvp_clarification_and_refusal_escalate_without_human_decision(
    db_engine: Engine, tmp_path: Path, outcome: StepExecutorOutcome, error_code: str
) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(simulated_approvals_enabled=True)
    executor = _FixedOutcomeExecutor(outcome, error_code)
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config, executor=executor)
    seed_workflow_requested(db_engine, clock.now(), repository_id=106, issue_number=3, correlation_id="corr-escalate")
    view = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=106,
        issue_number=3,
        predicate=lambda item: item.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert view.state == "ESCALATED"
    assert view.escalation_reason == error_code
    fine_pairs = [
        (str(row.from_state), str(row.to_state), str(row.trigger)) for row in _transition_rows(db_engine, view.id)
    ]
    assert ("ANALYZING", "ESCALATED", outcome.value) in fine_pairs
    assert not any(row[1] == "COMPLETED" for row in fine_pairs)


def test_mvp_authorized_human_cancellation_stops_pipeline(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    specification_engine, gateway = _spec_and_gateway(db_engine, tmp_path, clock)
    config = MvpScenarioConfig(simulated_approvals_enabled=False)
    mvp = _build_runtime(db_engine, specification_engine, gateway, clock, config)
    seed_workflow_requested(db_engine, clock.now(), repository_id=107, issue_number=1, correlation_id="corr-cancel")
    paused = _run_cycles_until(
        mvp,
        db_engine,
        repository_id=107,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    scheduled_before = _rows(
        db_engine,
        select(workflow_outbox_events.c.id).where(
            workflow_outbox_events.c.aggregate_id == paused.id,
            workflow_outbox_events.c.event_type == "StepScheduled",
        ),
    )
    transitions_before = len(_transition_rows(db_engine, paused.id))
    maintainer = CallerModel(kind="HUMAN", role="maintainer", actor_id="human-maintainer")
    result = mvp.runtime.orchestrator.cancel_workflow(
        CancelWorkflowCommand(
            workflow_id=paused.id,
            reason="human cancellation",
            caller=maintainer,
            idempotency_key="mvp-human-cancel",
        )
    )
    assert result.state == "CANCELLED"
    cancelled = mvp.runtime.orchestrator.get_workflow(paused.id)
    assert cancelled.state == "CANCELLED"
    assert cancelled.terminal_reason == "human cancellation"
    assert cancelled.terminal_at is not None
    assert all(step.state not in ("PENDING", "LEASED") for step in cancelled.steps)
    for _ in range(5):
        mvp.runtime.maintenance_runner.run_once()
        clock.advance(10)
    final_view = mvp.runtime.orchestrator.get_workflow(paused.id)
    assert final_view.state == "CANCELLED"
    assert len(_transition_rows(db_engine, paused.id)) == transitions_before + 1
    scheduled_after = _rows(
        db_engine,
        select(workflow_outbox_events.c.id).where(
            workflow_outbox_events.c.aggregate_id == paused.id,
            workflow_outbox_events.c.event_type == "StepScheduled",
        ),
    )
    assert len(scheduled_after) == len(scheduled_before)
