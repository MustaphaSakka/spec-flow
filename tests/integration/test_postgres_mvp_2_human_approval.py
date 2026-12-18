from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from testcontainers.community.postgres import PostgresContainer

from specflow.agent_execution.adapters.simulated import default_simulated_agents
from specflow.agent_execution.application.runtime import AgentRuntime
from specflow.bootstrap.human_approval import build_human_approval_service
from specflow.bootstrap.human_approval_cli import main as cli_main
from specflow.bootstrap.mvp import (
    MvpRuntime,
    MvpScenarioConfig,
    build_persisted_mvp_runtime,
    seed_workflow_requested,
)
from specflow.event_delivery.adapters.observability import InMemoryMetricsCollector, JsonDeliveryLogger
from specflow.human_approval.adapters.outbound.identity.local_config import LocalIdentityProvider
from specflow.human_approval.adapters.outbound.persistence.tables import (
    approval_commands,
    approval_decisions,
    approval_history,
    approval_requests,
)
from specflow.human_approval.adapters.outbound.persistence.tables import (
    outbox_events as approval_outbox_events,
)
from specflow.human_approval.application.contracts import (
    ApprovalRequestView,
    CreateApprovalRequestCommand,
    DecideApprovalCommand,
)
from specflow.human_approval.application.ports import ArtifactTargetValidity
from specflow.human_approval.application.service import HumanApprovalService
from specflow.human_approval.domain.errors import (
    ApprovalIdempotencyConflictError,
    ApprovalRequestAlreadyDecidedError,
    OperatorNotFoundError,
    StaleArtifactError,
    UnauthorizedOperatorError,
)
from specflow.human_approval.domain.value_objects import (
    ApprovalStatus,
    ArtifactTarget,
    DecisionOutcome,
    GateType,
    OperatorPrincipal,
)
from specflow.shared.ids import Uuid4Generator
from specflow.specification.application.contracts.commands import (
    ApplyApprovalDecisionCommand,
    ProposeArtifactVersionCommand,
    SubmitForValidationCommand,
)
from specflow.specification.application.errors import UnauthorizedActorError as SddUnauthorizedActorError
from specflow.specification.domain.value_objects import ActorKind, ArtifactType
from specflow.workflow.adapters.agent_step_executor import SimulatedAgentStepExecutor
from specflow.workflow.adapters.persistence.tables import outbox_events as workflow_outbox_events
from specflow.workflow.adapters.persistence.tables import workflow_transitions
from specflow.workflow.adapters.sdd_client import SpecificationEngineSddPort
from specification_support import caller_model, functional_content, requirement, system_caller

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
HASH = "sha256:" + "b" * 64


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
        "approval.outbox_events, approval.approval_commands, approval.approval_history, "
        "approval.approval_decisions, approval.approval_requests, "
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
        "specification.artifact_type_definitions, github_integration.outbox_events"
    )
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
    yield migrated_engine


def _count(db_engine: Engine, table: Any, where: Any | None = None) -> int:
    statement = select(func.count()).select_from(table)
    if where is not None:
        statement = statement.where(where)
    with db_engine.connect() as connection:
        return int(connection.execute(statement).scalar_one())


def _rows(db_engine: Engine, statement: Any) -> list[Any]:
    with db_engine.connect() as connection:
        return list(connection.execute(statement).all())


def _provider() -> LocalIdentityProvider:
    return LocalIdentityProvider(
        {
            "alice": OperatorPrincipal(
                operator_id="alice",
                roles=frozenset({"maintainer"}),
                permissions=frozenset({"approval.read", "approval.decide"}),
            ),
            "bob": OperatorPrincipal(
                operator_id="bob",
                roles=frozenset({"operator"}),
                permissions=frozenset({"approval.read"}),
            ),
            "carol": OperatorPrincipal(
                operator_id="carol",
                roles=frozenset({"viewer"}),
                permissions=frozenset({"approval.read", "approval.decide"}),
            ),
            "dave": OperatorPrincipal(
                operator_id="dave",
                roles=frozenset({"operator"}),
                permissions=frozenset({"approval.read", "approval.decide.spec"}),
            ),
        }
    )


class _StaticArtifactStatusPort:
    def __init__(self, *, current: bool = True, reason: str | None = None) -> None:
        self.current = current
        self.reason = reason
        self.calls: list[ArtifactTarget] = []

    def inspect(self, target: ArtifactTarget) -> ArtifactTargetValidity:
        self.calls.append(target)
        return ArtifactTargetValidity(
            found=True,
            current=self.current,
            reason=None if self.current else (self.reason or "artifact_superseded"),
            artifact_type=target.artifact_type,
            status="VALIDATED" if self.current else "SUPERSEDED",
            freshness="FRESH" if self.current else "STALE",
            usable=False,
            latest_version=target.version if self.current else target.version + 1,
            latest_status="VALIDATED",
        )


def _service(
    db_engine: Engine,
    clock: MutableClock,
    *,
    provider: LocalIdentityProvider | None = None,
    artifact_port: Any | None = None,
) -> HumanApprovalService:
    return build_human_approval_service(
        engine=db_engine,
        identity_provider=provider or _provider(),
        artifact_status_port=artifact_port or _StaticArtifactStatusPort(),
        clock=clock,
        id_generator=Uuid4Generator(),
        logger=JsonDeliveryLogger("specflow.human_approval"),
        metrics=InMemoryMetricsCollector(),
    )


def _command(gate: GateType = GateType.SPEC, **overrides: Any) -> CreateApprovalRequestCommand:
    step_name = {GateType.SPEC: "specify", GateType.PLAN: "plan", GateType.PR: "review"}[gate]
    artifact_type = {GateType.SPEC: "FUNCTIONAL_SPECIFICATION", GateType.PLAN: "IMPLEMENTATION_PLAN"}.get(gate)
    values: dict[str, Any] = {
        "workflow_run_id": uuid4(),
        "workflow_step_id": uuid4(),
        "workflow_step_name": step_name,
        "gate_type": gate,
        "scope_id": uuid4() if gate is not GateType.PR else None,
        "artifact_id": uuid4() if gate is not GateType.PR else None,
        "artifact_type": artifact_type,
        "artifact_version": 1 if gate is not GateType.PR else None,
        "artifact_version_id": uuid4() if gate is not GateType.PR else None,
        "content_hash": HASH if gate is not GateType.PR else None,
        "schema_version": 1 if gate is not GateType.PR else None,
        "correlation_id": "corr-approval-unit",
        "idempotency_key": f"approval-gate:{uuid4()}",
    }
    values.update(overrides)
    return CreateApprovalRequestCommand(**values)


def _drive(
    mvp: MvpRuntime,
    *,
    repository_id: int,
    issue_number: int,
    predicate: Callable[[Any], bool],
    max_cycles: int = 250,
) -> Any:
    last_view = None
    for _ in range(max_cycles):
        mvp.runtime.maintenance_runner.run_once()
        last_view = mvp.runtime.orchestrator.get_latest_workflow_for_issue(repository_id, issue_number)
        if last_view is not None and predicate(last_view):
            return last_view
    state = last_view.state if last_view is not None else "NO_WORKFLOW"
    raise AssertionError(f"condition not reached in {max_cycles} cycles (state={state})")


def _pending(mvp: MvpRuntime, operator_id: str = "alice") -> list[ApprovalRequestView]:
    assert mvp.human_approval is not None
    return mvp.human_approval.list_pending_requests(operator_id)


def _persisted_runtime(
    db_engine: Engine,
    tmp_path: Path,
    clock: MutableClock,
    *,
    config: MvpScenarioConfig | None = None,
    executor: Any | None = None,
    provider: LocalIdentityProvider | None = None,
) -> MvpRuntime:
    return build_persisted_mvp_runtime(
        engine=db_engine,
        content_store_path=tmp_path / "content",
        identity_provider=provider or _provider(),
        config=config or MvpScenarioConfig(),
        clock=clock,
        auto_start_maintenance=False,
        executor=executor,
    )


def _transitions(db_engine: Engine, workflow_id: UUID) -> list[Any]:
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


# ---------------------------------------------------------------------------
# Persistance, audit, idempotence et décisions
# ---------------------------------------------------------------------------


def test_request_is_persisted_audited_and_create_is_idempotent(db_engine: Engine) -> None:
    clock = MutableClock()
    service = _service(db_engine, clock)
    command = _command()
    created = service.create_request(command)
    assert created.created is True
    assert created.request.status is ApprovalStatus.PENDING
    assert created.request.gate_type is GateType.SPEC
    assert created.request.workflow_step_name == "specify"
    assert _count(db_engine, approval_requests) == 1
    assert _count(db_engine, approval_commands) == 1
    history = service.list_history("alice", created.request.id)
    assert [entry.action for entry in history] == ["approval.requested"]
    assert history[0].actor_id == "workflow_orchestrator"
    assert history[0].status_to is ApprovalStatus.PENDING
    outbox = _rows(
        db_engine,
        select(approval_outbox_events.c.event_type, approval_outbox_events.c.payload),
    )
    assert len(outbox) == 1
    assert outbox[0].event_type == "ApprovalRequested"
    payload = outbox[0].payload
    assert payload["requestId"] == str(created.request.id)
    assert payload["target"]["type"] == "ARTIFACT"
    assert payload["target"]["gateKey"] == "SPEC"
    assert payload["target"]["artifactRef"]["artifact_id"] == str(created.request.artifact_id)
    assert payload["status"] == "PENDING"

    replay = service.create_request(command)
    assert replay.created is False
    assert replay.request.id == created.request.id
    assert _count(db_engine, approval_requests) == 1
    assert _count(db_engine, approval_commands) == 1
    assert _count(db_engine, approval_history) == 1
    assert _count(db_engine, approval_outbox_events) == 1

    with pytest.raises(ApprovalIdempotencyConflictError):
        service.create_request(command.model_copy(update={"correlation_id": "corr-different"}))
    assert _count(db_engine, approval_requests) == 1

    pending = service.list_pending_requests("alice")
    assert [item.id for item in pending] == [created.request.id]
    detail = service.get_request("alice", created.request.id)
    assert detail.decision is None
    assert detail.request.id == created.request.id


def test_decision_is_persisted_attributed_audited_immutable_and_idempotent(db_engine: Engine) -> None:
    clock = MutableClock()
    service = _service(db_engine, clock)
    first = service.create_request(_command()).request
    second = service.create_request(_command(GateType.PLAN)).request
    clock.advance(1)
    decision_command = DecideApprovalCommand(
        request_id=first.id,
        operator_id="alice",
        decision=DecisionOutcome.APPROVED,
        comment="  conforme  ",
        idempotency_key="decide-first",
    )
    approved = service.decide(decision_command)
    assert approved.created is True
    assert approved.request.status is ApprovalStatus.APPROVED
    assert approved.decision.operator_id == "alice"
    assert approved.decision.operator_roles == ("maintainer",)
    assert approved.decision.comment == "conforme"
    assert approved.request.decided_at == clock.now()
    assert _count(db_engine, approval_decisions) == 1
    assert _count(db_engine, approval_commands) == 3
    history = service.list_history("alice", first.id)
    assert [entry.action for entry in history] == ["approval.requested", "approval.approved"]
    assert history[1].actor_id == "alice"
    assert history[1].actor_kind == "HUMAN"
    assert history[1].status_to is ApprovalStatus.APPROVED
    events = _rows(
        db_engine,
        select(approval_outbox_events.c.event_type, approval_outbox_events.c.payload).where(
            approval_outbox_events.c.aggregate_id == first.id
        ),
    )
    assert [row.event_type for row in events] == ["ApprovalRequested", "ApprovalGranted"]
    granted = events[1].payload
    assert granted["status"] == "APPROVED"
    assert granted["approverRef"] == "alice"
    assert granted["approverRoles"] == ["maintainer"]
    assert granted["comment"] == "conforme"
    assert granted["target"]["artifactRef"]["artifact_id"] == str(first.artifact_id)

    replay = service.decide(decision_command)
    assert replay.created is False
    assert replay.decision.id == approved.decision.id
    assert _count(db_engine, approval_decisions) == 1
    assert _count(db_engine, approval_history) == 3
    assert _count(db_engine, approval_outbox_events) == 3
    with pytest.raises(ApprovalIdempotencyConflictError):
        service.decide(decision_command.model_copy(update={"comment": "autre"}))
    with pytest.raises(ApprovalRequestAlreadyDecidedError):
        service.decide(
            DecideApprovalCommand(
                request_id=first.id,
                operator_id="alice",
                decision=DecisionOutcome.REJECTED,
                comment="trop tard",
                idempotency_key="decide-different-key",
            )
        )

    with pytest.raises(DBAPIError):
        with db_engine.begin() as connection:
            connection.execute(
                text("UPDATE approval.approval_decisions SET comment = 'tampered' WHERE request_id = :id"),
                {"id": first.id},
            )
    with pytest.raises(DBAPIError):
        with db_engine.begin() as connection:
            connection.execute(
                text("DELETE FROM approval.approval_decisions WHERE request_id = :id"),
                {"id": first.id},
            )
    with pytest.raises(DBAPIError):
        with db_engine.begin() as connection:
            connection.execute(text("UPDATE approval.approval_history SET action = 'tampered'"))
    current = service.get_request("alice", first.id)
    assert current.decision is not None and current.decision.comment == "conforme"

    clock.advance(1)
    rejected = service.decide(
        DecideApprovalCommand(
            request_id=second.id,
            operator_id="alice",
            decision=DecisionOutcome.REJECTED,
            comment="plan incomplet",
            idempotency_key="decide-second",
        )
    )
    assert rejected.request.status is ApprovalStatus.REJECTED
    rejected_event = _rows(
        db_engine,
        select(approval_outbox_events.c.payload).where(
            approval_outbox_events.c.aggregate_id == second.id,
            approval_outbox_events.c.event_type == "ApprovalRejected",
        ),
    )
    assert len(rejected_event) == 1
    assert rejected_event[0].payload["reason"] == "plan incomplet"
    assert rejected_event[0].payload["comment"] == "plan incomplet"


def test_authorization_roles_permissions_and_unknown_operators(db_engine: Engine) -> None:
    clock = MutableClock()
    service = _service(db_engine, clock)
    spec_request = service.create_request(_command(GateType.SPEC)).request
    plan_request = service.create_request(_command(GateType.PLAN)).request

    for operator_id, expected in (
        ("bob", UnauthorizedOperatorError),
        ("carol", UnauthorizedOperatorError),
        ("mallory", OperatorNotFoundError),
        ("system", OperatorNotFoundError),
        ("coding_agent", OperatorNotFoundError),
        ("simulated-approver", OperatorNotFoundError),
    ):
        with pytest.raises(expected):
            service.decide(
                DecideApprovalCommand(
                    request_id=spec_request.id,
                    operator_id=operator_id,
                    decision=DecisionOutcome.APPROVED,
                    idempotency_key=f"denied-{operator_id}",
                )
            )
    with pytest.raises(UnauthorizedOperatorError):
        service.decide(
            DecideApprovalCommand(
                request_id=plan_request.id,
                operator_id="dave",
                decision=DecisionOutcome.APPROVED,
                idempotency_key="denied-dave-plan",
            )
        )
    assert _count(db_engine, approval_decisions) == 0
    assert _count(db_engine, approval_outbox_events) == 2
    assert _count(db_engine, approval_history) == 2
    dave_ok = service.decide(
        DecideApprovalCommand(
            request_id=spec_request.id,
            operator_id="dave",
            decision=DecisionOutcome.APPROVED,
            idempotency_key="allowed-dave-spec",
        )
    )
    assert dave_ok.request.status is ApprovalStatus.APPROVED
    assert dave_ok.decision.operator_id == "dave"
    with pytest.raises(UnauthorizedOperatorError):
        service.list_pending_requests("carol")
    with pytest.raises(OperatorNotFoundError):
        service.list_pending_requests("mallory")
    with pytest.raises(OperatorNotFoundError):
        service.get_request("mallory", spec_request.id)


def test_stale_artifact_status_refuses_decision_without_side_effects(db_engine: Engine) -> None:
    clock = MutableClock()
    port = _StaticArtifactStatusPort(current=False, reason="artifact_superseded")
    service = _service(db_engine, clock, artifact_port=port)
    request = service.create_request(_command(GateType.SPEC)).request
    with pytest.raises(StaleArtifactError):
        service.decide(
            DecideApprovalCommand(
                request_id=request.id,
                operator_id="alice",
                decision=DecisionOutcome.APPROVED,
                idempotency_key="stale-decision",
            )
        )
    assert _count(db_engine, approval_decisions) == 0
    assert _count(db_engine, approval_history) == 1
    assert _count(db_engine, approval_outbox_events) == 1
    assert service.get_request("alice", request.id).request.status is ApprovalStatus.PENDING
    assert len(port.calls) == 1


def test_concurrent_decisions_only_one_wins(db_engine: Engine) -> None:
    clock = MutableClock()
    service = _service(db_engine, clock)
    request = service.create_request(_command(GateType.PR)).request
    barrier = threading.Barrier(2)

    def worker(key: str, decision: DecisionOutcome) -> tuple[Any, BaseException | None]:
        barrier.wait(timeout=10)
        try:
            return (
                service.decide(
                    DecideApprovalCommand(
                        request_id=request.id,
                        operator_id="alice",
                        decision=decision,
                        idempotency_key=key,
                    )
                ),
                None,
            )
        except BaseException as exc:  # noqa: BLE001 - captured for assertion in main thread
            return None, exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(worker, "concurrent-approve", DecisionOutcome.APPROVED),
            pool.submit(worker, "concurrent-reject", DecisionOutcome.REJECTED),
        ]
        results = [future.result(timeout=20) for future in futures]
    successes = [result for result, _ in results if result is not None]
    errors = [error for _, error in results if error is not None]
    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], ApprovalRequestAlreadyDecidedError)
    assert _count(db_engine, approval_decisions) == 1
    assert _count(db_engine, approval_history) == 2
    assert _count(db_engine, approval_outbox_events) == 2
    final = service.get_request("alice", request.id)
    assert final.request.status in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED)
    assert final.decision is not None


# ---------------------------------------------------------------------------
# Intégration workflow persistée (portes SPEC / PLAN / PR)
# ---------------------------------------------------------------------------


def test_persisted_spec_plan_pr_gates_approve_reject_and_complete(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()

    class _LazyRecordingExecutor:
        def __init__(self) -> None:
            self.requests: list[Any] = []
            self.inner: SimulatedAgentStepExecutor | None = None

        def execute(self, request: Any) -> Any:
            self.requests.append(request)
            if self.inner is None:
                raise RuntimeError("executor not bound")
            return self.inner.execute(request)

    recording = _LazyRecordingExecutor()
    mvp = _persisted_runtime(db_engine, tmp_path, clock, executor=recording)
    recording.inner = SimulatedAgentStepExecutor(
        runtime=AgentRuntime(default_simulated_agents()),
        sdd=SpecificationEngineSddPort(mvp.specification_engine),  # type: ignore[arg-type]
    )
    seed_workflow_requested(db_engine, clock.now(), repository_id=201, issue_number=1, correlation_id="corr-mvp2-e2e")
    spec_view = _drive(
        mvp,
        repository_id=201,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    assert [step for step in spec_view.steps if step.state in ("PENDING", "LEASED")] == []
    pending_spec = _pending(mvp)
    assert len(pending_spec) == 1
    spec_request = pending_spec[0]
    assert spec_request.gate_type is GateType.SPEC
    assert spec_request.workflow_run_id == spec_view.id
    assert spec_request.workflow_step_name == "specify"
    assert spec_request.artifact_type == "FUNCTIONAL_SPECIFICATION"
    assert spec_request.artifact_version == 1
    assert spec_request.content_hash is not None
    assert spec_request.scope_id == spec_view.scope_id
    assert spec_request.status is ApprovalStatus.PENDING

    # Aucune décision ne peut être contournée par SYSTEM/agent via M2 tant que la demande est PENDING.
    assert mvp.specification_engine is not None and mvp.human_approval is not None
    m2_engine = mvp.specification_engine
    assert spec_request.artifact_id is not None and spec_request.artifact_version_id is not None
    system_attempt = m2_engine.apply_approval_decision(
        ApplyApprovalDecisionCommand(
            approval_ref=str(spec_request.id),
            artifact_id=spec_request.artifact_id,
            version_id=spec_request.artifact_version_id,
            caller=system_caller(),
            idempotency_key="sys-cannot-decide-pending",
        )
    )
    assert system_attempt.outcome == "PENDING"
    with pytest.raises(SddUnauthorizedActorError):
        m2_engine.apply_approval_decision(
            ApplyApprovalDecisionCommand(
                approval_ref=str(spec_request.id),
                artifact_id=spec_request.artifact_id,
                version_id=spec_request.artifact_version_id,
                caller=caller_model("coding_agent"),
                idempotency_key="agent-cannot-apply",
            )
        )
    for _ in range(3):
        mvp.runtime.maintenance_runner.run_once()
    assert mvp.runtime.orchestrator.get_workflow(spec_view.id).state == "AWAITING_SPEC_APPROVAL"

    clock.advance(1)
    spec_decision = mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=spec_request.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="spécification conforme",
            idempotency_key="approve-spec-1",
        )
    )
    assert spec_decision.request.status is ApprovalStatus.APPROVED
    plan_view = _drive(
        mvp,
        repository_id=201,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    artifacts = mvp.specification_engine.list_artifacts(spec_view.scope_id)
    functional = next(item for item in artifacts if item.artifact_type == "FUNCTIONAL_SPECIFICATION")
    latest_functional = max(functional.versions, key=lambda version: version.version_number)
    assert latest_functional.status == "APPROVED"
    assert latest_functional.approval_binding is not None
    assert latest_functional.approval_binding.approver_id == "alice"
    pending_plan = _pending(mvp)
    assert len(pending_plan) == 1
    plan_request = pending_plan[0]
    assert plan_request.gate_type is GateType.PLAN
    assert plan_request.workflow_run_id == plan_view.id
    assert plan_request.workflow_step_name == "plan"
    assert plan_request.artifact_type == "IMPLEMENTATION_PLAN"

    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=plan_request.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="plan validé",
            idempotency_key="approve-plan-1",
        )
    )
    first_pr_view = _drive(
        mvp,
        repository_id=201,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PR_APPROVAL",
    )
    pending_pr = _pending(mvp)
    assert len(pending_pr) == 1
    first_pr_request = pending_pr[0]
    assert first_pr_request.gate_type is GateType.PR
    assert first_pr_request.workflow_run_id == first_pr_view.id
    assert first_pr_request.workflow_step_name == "review"
    assert first_pr_request.artifact_id is None
    association = mvp.human_approval.get_artifact_association("alice", first_pr_request.id)
    assert association.has_artifact is False

    clock.advance(1)
    rejected_pr = mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=first_pr_request.id,
            operator_id="alice",
            decision=DecisionOutcome.REJECTED,
            comment="corriger les tests",
            idempotency_key="reject-pr-1",
        )
    )
    assert rejected_pr.request.status is ApprovalStatus.REJECTED
    second_pr_view = _drive(
        mvp,
        repository_id=201,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PR_APPROVAL" and len(_pending(mvp)) == 1,
    )
    assert second_pr_view.id == first_pr_view.id
    pending_pr_second = _pending(mvp)
    assert len(pending_pr_second) == 1
    second_pr_request = pending_pr_second[0]
    assert second_pr_request.id != first_pr_request.id
    assert second_pr_request.gate_type is GateType.PR
    implementation_requests = [request for request in recording.requests if request.step_name == "implement"]
    assert len(implementation_requests) >= 2
    assert implementation_requests[1].feedback is not None
    assert implementation_requests[1].feedback["reason"] == "corriger les tests"
    transitions = _transitions(db_engine, spec_view.id)
    assert any(
        str(row.from_state) == "AWAITING_PR_APPROVAL"
        and str(row.to_state) == "IMPLEMENTING"
        and str(row.trigger) == "ApprovalRejected"
        for row in transitions
    )

    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=second_pr_request.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="PR approuvée",
            idempotency_key="approve-pr-2",
        )
    )
    completed = _drive(
        mvp,
        repository_id=201,
        issue_number=1,
        predicate=lambda view: view.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert completed.state == "COMPLETED"
    assert completed.terminal_reason == "pull_request_created"
    requests = _rows(
        db_engine,
        select(approval_requests.c.gate_type, approval_requests.c.status).order_by(approval_requests.c.created_at),
    )
    assert [(str(row.gate_type), str(row.status)) for row in requests] == [
        ("SPEC", "APPROVED"),
        ("PLAN", "APPROVED"),
        ("PR", "REJECTED"),
        ("PR", "APPROVED"),
    ]
    assert _count(db_engine, approval_decisions) == 4
    outbox_types = [
        str(row[0])
        for row in _rows(
            db_engine,
            select(workflow_outbox_events.c.event_type).where(workflow_outbox_events.c.aggregate_id == completed.id),
        )
    ]
    assert "WorkflowCompleted" in outbox_types


def test_persisted_spec_rejection_triggers_correction_and_new_request(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    mvp = _persisted_runtime(db_engine, tmp_path, clock)
    seed_workflow_requested(
        db_engine, clock.now(), repository_id=202, issue_number=1, correlation_id="corr-mvp2-reject-spec"
    )
    _drive(
        mvp,
        repository_id=202,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    first = _pending(mvp)[0]
    assert mvp.human_approval is not None
    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=first.id,
            operator_id="alice",
            decision=DecisionOutcome.REJECTED,
            comment="exigences ambiguës",
            idempotency_key="reject-spec-1",
        )
    )
    revised_view = _drive(
        mvp,
        repository_id=202,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL" and len(_pending(mvp)) == 1,
    )
    assert revised_view.iteration_counts == {"correction": 1}
    second = _pending(mvp)[0]
    assert second.id != first.id
    assert first.artifact_version == 1
    assert second.artifact_version is not None and second.artifact_version >= 2
    old = mvp.human_approval.get_request("alice", first.id)
    assert old.request.status is ApprovalStatus.REJECTED
    assert old.decision is not None and old.decision.comment == "exigences ambiguës"
    transitions = _transitions(db_engine, revised_view.id)
    assert any(
        str(row.from_state) == "AWAITING_SPEC_APPROVAL"
        and str(row.to_state) == "SPECIFYING"
        and str(row.trigger) == "ApprovalRejected"
        for row in transitions
    )
    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=second.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="spécification revue",
            idempotency_key="approve-spec-2",
        )
    )
    plan_view = _drive(
        mvp,
        repository_id=202,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    assert plan_view.state == "AWAITING_PLAN_APPROVAL"
    first_plan_request = _pending(mvp)[0]
    assert first_plan_request.gate_type is GateType.PLAN
    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=first_plan_request.id,
            operator_id="alice",
            decision=DecisionOutcome.REJECTED,
            comment="plan trop vague",
            idempotency_key="reject-plan-1",
        )
    )
    revised_plan_view = _drive(
        mvp,
        repository_id=202,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL" and len(_pending(mvp)) == 1,
    )
    assert revised_plan_view.iteration_counts == {"correction": 2}
    second_plan_request = _pending(mvp)[0]
    assert second_plan_request.id != first_plan_request.id
    assert second_plan_request.gate_type is GateType.PLAN
    assert (
        second_plan_request.artifact_version is not None and second_plan_request.artifact_version >= 2
    )
    old_plan = mvp.human_approval.get_request("alice", first_plan_request.id)
    assert old_plan.request.status is ApprovalStatus.REJECTED
    assert old_plan.decision is not None and old_plan.decision.comment == "plan trop vague"


def test_persisted_pr_gate_disabled_completes_without_pr_request(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    config = MvpScenarioConfig(pr_gate_enabled=False)
    mvp = _persisted_runtime(db_engine, tmp_path, clock, config=config)
    seed_workflow_requested(
        db_engine, clock.now(), repository_id=203, issue_number=1, correlation_id="corr-mvp2-no-pr-gate"
    )
    assert mvp.human_approval is not None
    _drive(
        mvp,
        repository_id=203,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=_pending(mvp)[0].id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            idempotency_key="approve-spec-no-pr",
        )
    )
    _drive(
        mvp,
        repository_id=203,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    plan_request = _pending(mvp)[0]
    assert plan_request.gate_type is GateType.PLAN
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=plan_request.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            idempotency_key="approve-plan-no-pr",
        )
    )
    completed = _drive(
        mvp,
        repository_id=203,
        issue_number=1,
        predicate=lambda view: view.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert completed.state == "COMPLETED"
    gate_types = [str(row[0]) for row in _rows(db_engine, select(approval_requests.c.gate_type))]
    assert gate_types == ["SPEC", "PLAN"]


def test_persisted_decision_survives_restart_and_resumes_once(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    first_runtime = _persisted_runtime(db_engine, tmp_path, clock)
    seed_workflow_requested(
        db_engine, clock.now(), repository_id=204, issue_number=1, correlation_id="corr-mvp2-restart"
    )
    waiting = _drive(
        first_runtime,
        repository_id=204,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    request = _pending(first_runtime)[0]
    assert first_runtime.human_approval is not None
    clock.advance(1)
    first_runtime.human_approval.decide(
        DecideApprovalCommand(
            request_id=request.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="décision avant redémarrage",
            idempotency_key="approve-before-restart",
        )
    )
    # Décision et événement outbox commités ; aucun cycle de maintenance n'a encore repris le workflow.
    assert _count(db_engine, approval_decisions) == 1
    assert (
        _count(
            db_engine,
            approval_outbox_events,
            approval_outbox_events.c.aggregate_id == request.id,
        )
        == 2
    )
    assert first_runtime.runtime.orchestrator.get_workflow(waiting.id).state == "AWAITING_SPEC_APPROVAL"

    # Redémarrage : nouveaux objets, même base durable, aucune donnée en mémoire réutilisée.
    restarted = _persisted_runtime(db_engine, tmp_path, clock)
    resumed = _drive(
        restarted,
        repository_id=204,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    assert resumed.state == "AWAITING_PLAN_APPROVAL"
    transitions = _transitions(db_engine, waiting.id)
    assert (
        sum(
            1
            for row in transitions
            if str(row.from_state) == "AWAITING_SPEC_APPROVAL"
            and str(row.to_state) == "ARCHITECTING"
            and str(row.trigger) == "ArtifactApproved"
        )
        == 1
    )
    assert (
        sum(
            1
            for row in transitions
            if str(row.from_state) == "AWAITING_SPEC_APPROVAL" and str(row.to_state) == "SPECIFYING"
        )
        == 0
    )
    for _ in range(5):
        restarted.runtime.maintenance_runner.run_once()
    assert _count(db_engine, approval_decisions) == 1
    assert (
        _count(
            db_engine,
            approval_outbox_events,
            approval_outbox_events.c.aggregate_id == request.id,
        )
        == 2
    )
    assert (
        sum(
            1
            for row in _transitions(db_engine, waiting.id)
            if str(row.from_state) == "AWAITING_SPEC_APPROVAL" and str(row.to_state) == "ARCHITECTING"
        )
        == 1
    )


# ---------------------------------------------------------------------------
# CLI opérateur
# ---------------------------------------------------------------------------


def _write_operators_file(tmp_path: Path) -> Path:
    path = tmp_path / "operators.json"
    path.write_text(
        json.dumps(
            {
                "operators": {
                    "alice": {
                        "roles": ["maintainer"],
                        "permissions": ["approval.read", "approval.decide"],
                    },
                    "bob": {"roles": ["operator"], "permissions": ["approval.read"]},
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def test_cli_operator_flow_pending_show_artifact_approve_reject_history(
    db_engine: Engine, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = MutableClock()
    mvp = _persisted_runtime(db_engine, tmp_path, clock)
    seed_workflow_requested(db_engine, clock.now(), repository_id=205, issue_number=1, correlation_id="corr-mvp2-cli")
    _drive(
        mvp,
        repository_id=205,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    request = _pending(mvp)[0]
    operators_file = _write_operators_file(tmp_path)
    db_url = db_engine.url.render_as_string(hide_password=False)

    def run_cli(*args: str, operator_id: str = "alice") -> int:
        return cli_main(
            [
                "--database-url",
                db_url,
                "--operators-file",
                str(operators_file),
                "--operator-id",
                operator_id,
                "--content-store-path",
                str(tmp_path / "content"),
                *args,
            ]
        )

    assert run_cli("pending") == 0
    pending_payload = json.loads(capsys.readouterr().out)
    assert [item["id"] for item in pending_payload] == [str(request.id)]
    assert pending_payload[0]["gate_type"] == "SPEC"

    assert run_cli("show", str(request.id)) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["request"]["id"] == str(request.id)
    assert shown["decision"] is None

    assert run_cli("artifact", str(request.id)) == 0
    artifact_payload = json.loads(capsys.readouterr().out)
    assert artifact_payload["has_artifact"] is True
    assert artifact_payload["artifact_id"] == str(request.artifact_id)
    assert artifact_payload["exists"] is True
    assert artifact_payload["current"] is True
    assert artifact_payload["status"] == "VALIDATED"
    assert artifact_payload["freshness"] == "FRESH"

    assert (
        run_cli(
            "approve",
            str(request.id),
            "--comment",
            "validé via CLI",
            "--idempotency-key",
            "cli-approve-1",
        )
        == 0
    )
    approved = json.loads(capsys.readouterr().out)
    assert approved["request"]["status"] == "APPROVED"
    assert approved["request"]["id"] == str(request.id)
    assert approved["decision"]["operator_id"] == "alice"
    assert approved["decision"]["decision"] == "APPROVED"
    assert approved["decision"]["comment"] == "validé via CLI"
    # Rejeu idempotent de la commande CLI avec la même clé : même décision, aucun doublon.
    assert (
        run_cli(
            "approve",
            str(request.id),
            "--comment",
            "validé via CLI",
            "--idempotency-key",
            "cli-approve-1",
        )
        == 0
    )
    replay_approved = json.loads(capsys.readouterr().out)
    assert replay_approved["decision"]["id"] == approved["decision"]["id"]
    assert _count(db_engine, approval_decisions) == 1

    assert run_cli("history", "--request-id", str(request.id)) == 0
    history = json.loads(capsys.readouterr().out)
    assert [item["action"] for item in history] == ["approval.requested", "approval.approved"]
    assert history[1]["actor_id"] == "alice"

    # La reprise du workflow après décision CLI passe par les mêmes mécanismes persistés.
    clock.advance(1)
    _drive(
        mvp,
        repository_id=205,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    plan_request = _pending(mvp)[0]
    assert (
        run_cli(
            "reject",
            str(plan_request.id),
            "--comment",
            "plan trop vague",
            "--idempotency-key",
            "cli-reject-1",
        )
        == 0
    )
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["request"]["status"] == "REJECTED"
    assert rejected["decision"]["decision"] == "REJECTED"
    assert rejected["decision"]["comment"] == "plan trop vague"
    revised_plan_view = _drive(
        mvp,
        repository_id=205,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL" and len(_pending(mvp)) == 1,
    )
    assert revised_plan_view.iteration_counts == {"correction": 1}

    # Un opérateur non autorisé à décider échoue proprement, sans modifier la demande.
    unauthorized = run_cli("approve", str(_pending(mvp)[0].id), operator_id="bob")
    assert unauthorized == 1
    error_payload = json.loads(capsys.readouterr().err)
    assert error_payload["error"]["code"] in ("OperatorNotFoundError", "UnauthorizedOperatorError")
    assert cli_main(["pending"], environ={}) == 1
    missing = json.loads(capsys.readouterr().err)
    assert missing["error"]["code"] == "missing_configuration"


# ---------------------------------------------------------------------------
# Détection réellement intégrée d'un artefact obsolète (M2 + Human Approval)
# ---------------------------------------------------------------------------


def test_real_m2_superseded_artifact_cannot_be_decided(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    mvp = _persisted_runtime(db_engine, tmp_path, clock)
    seed_workflow_requested(db_engine, clock.now(), repository_id=206, issue_number=1, correlation_id="corr-mvp2-stale")
    _drive(
        mvp,
        repository_id=206,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    request = _pending(mvp)[0]
    assert mvp.human_approval is not None and mvp.specification_engine is not None
    assert request.artifact_id is not None and request.scope_id is not None
    artifact_view = mvp.specification_engine.get_artifact(request.artifact_id)
    caller = caller_model("maintainer", kind=ActorKind.HUMAN, actor_id="alice")
    v2_content = functional_content([requirement("REQ-001"), requirement("REQ-002")])
    v2 = mvp.specification_engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=request.scope_id,
            artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
            schema_version=1,
            content=v2_content,
            caller=caller,
            idempotency_key="propose-functional-v2",
            artifact_id=request.artifact_id,
            expected_version=artifact_view.revision,
        )
    )
    validation = mvp.specification_engine.submit_for_validation(
        SubmitForValidationCommand(
            artifact_id=v2.artifact_id,
            version_id=v2.version_id,
            caller=caller,
            idempotency_key="validate-functional-v2",
        )
    )
    assert validation.outcome == "PASSED"
    with pytest.raises(StaleArtifactError):
        mvp.human_approval.decide(
            DecideApprovalCommand(
                request_id=request.id,
                operator_id="alice",
                decision=DecisionOutcome.APPROVED,
                comment="trop tard",
                idempotency_key="stale-real-decision",
            )
        )
    assert _count(db_engine, approval_decisions) == 0
    assert mvp.human_approval.get_request("alice", request.id).request.status is ApprovalStatus.PENDING
    association = mvp.human_approval.get_artifact_association("alice", request.id)
    assert association.current is False
    assert association.stale_reason == "artifact_superseded"
