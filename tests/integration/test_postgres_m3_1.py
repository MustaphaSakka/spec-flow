from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, insert, inspect, select, text
from sqlalchemy.exc import IntegrityError
from testcontainers.community.postgres import PostgresContainer

from observability_support import RecordingTracer
from specflow.event_delivery.adapters.observability import InMemoryMetricsCollector
from specflow.event_delivery.adapters.outbox_sources import (
    M1_OUTBOX,
    m1_source_factory,
    m2_source_factory,
)
from specflow.event_delivery.adapters.persistence.inbox_store import (
    SqlAlchemyInboxParticipant,
    SqlAlchemyInboxWorkerStore,
)
from specflow.event_delivery.adapters.persistence.relay_uow import SqlAlchemyRelayUnitOfWorkFactory
from specflow.event_delivery.adapters.persistence.tables import (
    audit_log as eventing_audit_log,
)
from specflow.event_delivery.adapters.persistence.tables import (
    dead_letters,
    inbox_messages,
    relay_attempts,
    replay_commands,
)
from specflow.event_delivery.adapters.subscriptions import StaticSubscriptionRegistry
from specflow.event_delivery.application.contracts import (
    ENVELOPE_VERSION,
    LeaseLostError,
    ReplayConflictError,
    RetryPolicy,
    Subscription,
    TransientMessageError,
)
from specflow.event_delivery.application.inbox_worker import InboxWorker
from specflow.event_delivery.application.relay import OutboxRelay
from specflow.shared.ids import Uuid4Generator
from specflow.specification.adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from specflow.specification.adapters.outbound.content.filesystem_store import FileSystemContentStore
from specflow.specification.adapters.outbound.persistence.uow import (
    SqlAlchemySpecificationUnitOfWorkFactory,
)
from specflow.specification.adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from specflow.specification.application.contracts.commands import (
    ApplyApprovalDecisionCommand,
    ProposeArtifactVersionCommand,
    RequestArtifactApprovalCommand,
    RevokeApprovalCommand,
    SubmitForValidationCommand,
)
from specflow.specification.application.dto import ApprovalDecisionData
from specflow.specification.application.engine import SpecificationEngine
from specflow.specification.domain.value_objects import ApprovalDecisionOutcome, ArtifactType
from specflow.workflow.adapters.persistence.tables import (
    artifact_scope_index,
    step_attempts,
    workflow_steps,
    workflow_transitions,
)
from specflow.workflow.adapters.persistence.tables import outbox_events as workflow_outbox_events
from specflow.workflow.adapters.persistence.tables import workflow_runs as workflow_runs_table
from specflow.workflow.adapters.persistence.uow import SqlAlchemyWorkflowUnitOfWorkFactory
from specflow.workflow.adapters.sdd_client import SpecificationEngineSddPort
from specflow.workflow.application.contracts import (
    AbandonWorkflowCommand,
    CallerModel,
    CancelWorkflowCommand,
    RerunWorkflowCommand,
    ResumeEscalationCommand,
    StepExecutionRequest,
    StepExecutionResult,
    StepExecutorOutcome,
)
from specflow.workflow.application.errors import (
    IdempotencyConflictError,
    SddUnavailableError,
    UnauthorizedWorkflowActorError,
    WorkflowConflictError,
)
from specflow.workflow.application.orchestrator import WorkflowConfig
from specflow.workflow.application.step_service import (
    StepRetryPolicy,
    WorkflowStepService,
    WorkflowStepServiceConfig,
)
from specflow.workflow.bootstrap.container import WorkflowRuntime, build_workflow_runtime
from specflow.workflow.bootstrap.maintenance import MaintenanceConfig
from specflow.workflow.domain.errors import InvalidTransitionError
from specflow.workflow.domain.value_objects import (
    WorkflowRunId,
    WorkflowState,
    WorkflowStepId,
)
from specification_support import (
    architecture_content,
    caller_model,
    functional_content,
    plan_content,
    prd_content,
    requirement,
    system_caller,
)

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
        "specification.artifact_type_definitions, github_integration.outbox_events"
    )
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
    yield migrated_engine


@dataclass
class Harness:
    db_engine: Engine
    spec: SpecificationEngine
    gateway: InMemoryApprovalGateway
    clock: MutableClock
    runtime: WorkflowRuntime
    metrics: InMemoryMetricsCollector


def _make_harness(
    db_engine: Engine,
    tmp_path: Path,
    *,
    clock: MutableClock | None = None,
    executor: Any = None,
    workflow_config: WorkflowConfig | None = None,
    step_config: WorkflowStepServiceConfig | None = None,
    worker_id: str = "worker-1",
    inbox_max_attempts: int = 5,
    inbox_lease_ttl_seconds: int = 30,
    inbox_heartbeat_interval_seconds: float = 10.0,
    sdd_port: Any = None,
    metrics: InMemoryMetricsCollector | None = None,
    tracer: Any = None,
    maintenance_config: MaintenanceConfig | None = None,
    auto_start_maintenance: bool = False,
    maintenance_monotonic: Any = None,
) -> Harness:
    active_clock = clock if clock is not None else MutableClock()
    gateway = InMemoryApprovalGateway()
    spec = SpecificationEngine(
        uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(db_engine),
        content_store=FileSystemContentStore(tmp_path / "content"),
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=gateway,
        semantic_analysis=None,
        clock=active_clock,
        id_generator=Uuid4Generator(),
    )
    spec.seed_builtin_configuration()
    collector = metrics if metrics is not None else InMemoryMetricsCollector()
    runtime = build_workflow_runtime(
        engine=db_engine,
        specification_engine=spec,
        workflow_config=workflow_config,
        step_config=step_config,
        executor=executor,
        sdd_port=sdd_port,
        clock=active_clock,
        id_generator=Uuid4Generator(),
        worker_id=worker_id,
        inbox_max_attempts=inbox_max_attempts,
        inbox_lease_ttl_seconds=inbox_lease_ttl_seconds,
        inbox_heartbeat_interval_seconds=inbox_heartbeat_interval_seconds,
        metrics=collector,
        tracer=tracer,
        maintenance_config=maintenance_config,
        auto_start_maintenance=auto_start_maintenance,
        maintenance_monotonic=maintenance_monotonic,
    )
    return Harness(db_engine, spec, gateway, active_clock, runtime, collector)


def _count(db_engine: Engine, table: Any) -> int:
    with db_engine.connect() as connection:
        return int(connection.execute(select(func.count()).select_from(table)).scalar_one())


def _scalar(db_engine: Engine, statement: Any) -> Any:
    with db_engine.connect() as connection:
        return connection.execute(statement).scalar()


def _seed_workflow_outbox(
    db_engine: Engine,
    now: datetime,
    *,
    repository_id: int = 101,
    issue_number: int = 7,
    event_id: UUID | None = None,
    idempotency_key: str = "wf-idem-1",
    correlation_id: str = "corr-wf-1",
    aggregate_id: UUID | None = None,
) -> UUID:
    eid = event_id or uuid4()
    payload = {
        "eventId": str(eid),
        "eventType": "WorkflowRequested",
        "schemaVersion": "1",
        "occurredAt": now.isoformat(),
        "idempotencyKey": idempotency_key,
        "correlationId": correlation_id,
        "intakeId": str(uuid4()),
        "source": "github",
        "deliveryId": f"delivery-{eid}",
        "repository": {
            "id": repository_id,
            "fullName": "org/repo",
            "defaultBranch": "main",
            "installationId": 999,
        },
        "issue": {
            "id": 5000 + issue_number,
            "number": issue_number,
            "title": "Implement feature",
            "body": "details",
            "authorLogin": "octocat",
            "labels": ["specflow"],
            "state": "open",
            "htmlUrl": f"https://github.com/org/repo/issues/{issue_number}",
            "createdAt": now.isoformat(),
            "updatedAt": now.isoformat(),
            "contentHash": "sha256:" + "a" * 64,
            "untrusted": True,
        },
        "activation": {"label": "specflow", "rule": "label-opt-in", "policyVersion": "1"},
    }
    with db_engine.begin() as connection:
        connection.execute(
            insert(M1_OUTBOX).values(
                id=eid,
                aggregate_type="issue_intake",
                aggregate_id=aggregate_id or uuid4(),
                event_type="WorkflowRequested",
                schema_version="1",
                payload=payload,
                occurred_at=now,
                published_at=None,
                attempts=0,
            )
        )
    return eid


def _insert_synthetic_inbox(
    db_engine: Engine,
    *,
    source_module: str,
    event_type: str,
    payload: dict[str, Any],
    now: datetime,
    correlation_id: str = "corr-synthetic",
    inbox_id: UUID | None = None,
    max_attempts: int = 5,
) -> tuple[UUID, UUID]:
    message_id = inbox_id or uuid4()
    event_id = uuid4()
    payload_hash = (
        "sha256:" + sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
    )
    with db_engine.begin() as connection:
        connection.execute(
            insert(inbox_messages).values(
                id=message_id,
                consumer_name="workflow",
                source_module=source_module,
                source_event_id=event_id,
                envelope_version=ENVELOPE_VERSION,
                event_type=event_type,
                schema_version="1",
                occurred_at=now,
                aggregate_type="synthetic",
                aggregate_id=uuid4(),
                idempotency_key=f"synthetic-{event_id}",
                correlation_id=correlation_id,
                causation_id=None,
                payload=payload,
                payload_hash=payload_hash,
                received_at=now,
                status="PENDING",
                attempts=0,
                max_attempts=max_attempts,
                next_attempt_at=now,
                lease_epoch=0,
            )
        )
    return message_id, event_id


def _drain(harness: Harness, *, max_rounds: int = 200) -> None:
    for _ in range(max_rounds):
        stats = harness.runtime.relay.run_once(max_events_per_source=100)
        assert stats.failures == 0, "relay failures during drain"
        processed = False
        while harness.runtime.inbox_worker.run_once():
            processed = True
        if stats.published == 0 and not processed:
            return
    raise AssertionError("event drain did not converge")


def _workflow_id_for(db_engine: Engine, repository_id: int = 101, issue_number: int = 7) -> UUID:
    rows = _scalar(
        db_engine,
        select(workflow_runs_table.c.id)
        .where(
            workflow_runs_table.c.repository_id == repository_id,
            workflow_runs_table.c.issue_number == issue_number,
        )
        .order_by(workflow_runs_table.c.created_at.desc()),
    )
    if rows is None:
        raise AssertionError("workflow not found")
    return UUID(str(rows))


def _create_workflow(
    harness: Harness,
    *,
    repository_id: int = 101,
    issue_number: int = 7,
    idempotency_key: str = "wf-idem-1",
    correlation_id: str = "corr-wf-1",
) -> UUID:
    now = harness.clock.now()
    _seed_workflow_outbox(
        harness.db_engine,
        now,
        repository_id=repository_id,
        issue_number=issue_number,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )
    _drain(harness)
    workflow_id = _workflow_id_for(harness.db_engine, repository_id, issue_number)
    return workflow_id


def _scope_id_for(repository_id: int = 101, issue_number: int = 7) -> UUID:
    return uuid5(NAMESPACE_URL, f"specflow:scope:{repository_id}:{issue_number}")


def _propose(
    harness: Harness,
    scope_id: UUID,
    artifact_type: ArtifactType,
    content: dict[str, Any],
    key: str,
    *,
    caller_role: str = "specification_agent",
    artifact_id: UUID | None = None,
) -> Any:
    return harness.spec.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=scope_id,
            artifact_type=artifact_type,
            schema_version=1,
            content=content,
            caller=caller_model(caller_role),
            idempotency_key=key,
            artifact_id=artifact_id,
        )
    )


def _validate(harness: Harness, result: Any, key: str, *, role: str = "specification_agent") -> Any:
    return harness.spec.submit_for_validation(
        SubmitForValidationCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller_model(role),
            idempotency_key=key,
        )
    )


def _approve(harness: Harness, result: Any, key: str, *, role: str = "specification_agent") -> Any:
    request = harness.spec.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller_model(role),
            idempotency_key=f"approval-req-{key}",
        )
    )
    assert request.approval_ref is not None
    now = harness.clock.now()
    harness.gateway.set_decision(
        request.approval_ref,
        ApprovalDecisionData(
            approval_ref=request.approval_ref,
            decision=ApprovalDecisionOutcome.APPROVED,
            content_hash=result.content_hash,
            schema_version=result.schema_version,
            approver_id="reviewer-1",
            decided_at=now,
            expires_at=now + timedelta(hours=1),
            policy_version="minimal@v1",
        ),
    )
    return harness.spec.apply_approval_decision(
        ApplyApprovalDecisionCommand(
            approval_ref=request.approval_ref,
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=system_caller(),
            idempotency_key=f"approval-apply-{key}",
        )
    )


def _advance_functional_await_approval(harness: Harness, scope_id: UUID, *, key: str = "func-1") -> Any:
    functional = _propose(harness, scope_id, ArtifactType.FUNCTIONAL_SPECIFICATION, functional_content(), key)
    validation = _validate(harness, functional, f"validate-{key}")
    assert validation.outcome == "PASSED"
    _drain(harness)
    return functional


def _approval_payload(
    *,
    target_type: str,
    workflow_run_id: UUID | None = None,
    scope_id: UUID | None = None,
    gate_key: str | None = None,
    artifact_id: UUID | None = None,
) -> dict[str, Any]:
    target: dict[str, Any] = {"type": target_type}
    if workflow_run_id is not None:
        target["workflowRunId"] = str(workflow_run_id)
    if scope_id is not None:
        target["scopeId"] = str(scope_id)
    if gate_key is not None:
        target["gateKey"] = gate_key
    if artifact_id is not None:
        target["artifactRef"] = {
            "artifact_id": str(artifact_id),
            "version": 1,
            "content_hash": "sha256:" + "b" * 64,
            "schema_version": 1,
        }
    return {
        "requestId": f"approval-{uuid4()}",
        "target": target,
        "status": "PENDING",
        "correlationId": "corr-synthetic",
    }


def _deliver_synthetic_approval(harness: Harness, event_type: str, payload: dict[str, Any]) -> None:
    _insert_synthetic_inbox(
        harness.db_engine,
        source_module="human_approval",
        event_type=event_type,
        payload=payload,
        now=harness.clock.now(),
    )
    assert harness.runtime.inbox_worker.run_once() is True


def _workflow_events(db_engine: Engine, workflow_id: UUID) -> list[str]:
    with db_engine.connect() as connection:
        return [
            str(row[0])
            for row in connection.execute(
                select(workflow_outbox_events.c.event_type)
                .where(workflow_outbox_events.c.aggregate_id == workflow_id)
                .order_by(workflow_outbox_events.c.occurred_at, workflow_outbox_events.c.id)
            ).all()
        ]


# ============================================================================
# Migration / schema
# ============================================================================


def test_migration_creates_eventing_and_workflow_schemas_tables_and_indexes(migrated_engine: Engine) -> None:
    inspector = inspect(migrated_engine)
    assert {"github_integration", "specification", "eventing", "workflow"} <= set(inspector.get_schema_names())
    assert {
        "inbox_messages",
        "dead_letters",
        "relay_attempts",
        "subscriptions",
        "replay_commands",
        "audit_log",
    } <= set(inspector.get_table_names(schema="eventing"))
    assert {
        "workflow_runs",
        "workflow_steps",
        "step_attempts",
        "workflow_transitions",
        "workflow_commands",
        "outbox_events",
        "artifact_scope_index",
    } <= set(inspector.get_table_names(schema="workflow"))
    run_indexes = {idx["name"] for idx in inspector.get_indexes("workflow_runs", schema="workflow")}
    step_indexes = {idx["name"] for idx in inspector.get_indexes("workflow_steps", schema="workflow")}
    assert "uq_workflow_runs_active_issue" in run_indexes
    assert "uq_workflow_active_step" in step_indexes
    inbox_uniques = {item["name"] for item in inspector.get_unique_constraints("inbox_messages", schema="eventing")}
    assert "uq_inbox_consumer_event" in inbox_uniques


def test_workflow_active_issue_partial_unique_index_enforced(db_engine: Engine) -> None:
    now = START
    base = {
        "repository_id": 321,
        "issue_number": 11,
        "source_intake_id": None,
        "source_delivery_id": None,
        "scope_id": uuid4(),
        "cycle": 1,
        "revision": 1,
        "correlation_id": "corr",
        "policy_version": None,
        "risk_level": None,
        "iteration_counts": {},
        "limits": {"max_attempts_per_step": 3, "max_steps": None, "max_duration_seconds": None},
        "terminal_reason": None,
        "escalation_reason": None,
        "suspended_at": None,
        "terminal_at": None,
        "created_at": now,
        "updated_at": now,
    }
    with db_engine.begin() as connection:
        connection.execute(
            insert(workflow_runs_table).values(
                id=uuid4(),
                request_event_id=uuid4(),
                request_idempotency_key="k1",
                state="ANALYZING",
                **base,
            )
        )
    with pytest.raises(IntegrityError):
        with db_engine.begin() as connection:
            connection.execute(
                insert(workflow_runs_table).values(
                    id=uuid4(),
                    request_event_id=uuid4(),
                    request_idempotency_key="k2",
                    state="SPECIFYING",
                    **base,
                )
            )
    # Terminal workflows do not block a new active workflow for the same issue.
    with db_engine.begin() as connection:
        connection.execute(
            insert(workflow_runs_table).values(
                id=uuid4(),
                request_event_id=uuid4(),
                request_idempotency_key="k3",
                state="COMPLETED",
                **base,
            )
        )


# ============================================================================
# Event Delivery
# ============================================================================


def test_relay_outbox_to_inbox_is_atomic_and_deduplicates(db_engine: Engine) -> None:
    event_id = _seed_workflow_outbox(db_engine, START)
    factory = SqlAlchemyRelayUnitOfWorkFactory(db_engine, [m1_source_factory, m2_source_factory])
    envelope_holder: dict[str, Any] = {}

    # Crash before commit: neither inbox insertion nor published_at survives.
    uow = factory.create()
    uow.begin()
    envelope = uow.sources[0].claim_one_unpublished(START)
    assert envelope is not None and envelope.event_id == event_id
    envelope_holder["envelope"] = envelope
    assert uow.inbox.insert_if_absent("workflow", envelope, 5, START) is True
    uow.sources[0].mark_published(event_id, START)
    uow.rollback()
    assert _count(db_engine, inbox_messages) == 0
    assert _scalar(db_engine, select(M1_OUTBOX.c.published_at).where(M1_OUTBOX.c.id == event_id)) is None
    assert _count(db_engine, relay_attempts) == 0

    # Restart after crash: a new transaction relays and marks published atomically.
    uow = factory.create()
    uow.begin()
    envelope = uow.sources[0].claim_one_unpublished(START)
    assert envelope is not None
    assert uow.inbox.insert_if_absent("workflow", envelope, 5, START) is True
    uow.sources[0].mark_published(event_id, START)
    uow.commit()
    assert _count(db_engine, inbox_messages) == 1
    published_at = _scalar(db_engine, select(M1_OUTBOX.c.published_at).where(M1_OUTBOX.c.id == event_id))
    assert published_at is not None
    attempts = _scalar(db_engine, select(M1_OUTBOX.c.attempts).where(M1_OUTBOX.c.id == event_id))
    assert attempts == 1

    # At-least-once duplicate delivery: reset outbox publication and relay same event again.
    with db_engine.begin() as connection:
        connection.execute(M1_OUTBOX.update().where(M1_OUTBOX.c.id == event_id).values(published_at=None))
    uow = factory.create()
    uow.begin()
    envelope = uow.sources[0].claim_one_unpublished(START)
    assert envelope is not None
    assert uow.inbox.insert_if_absent("workflow", envelope, 5, START) is False
    uow.sources[0].mark_published(event_id, START)
    uow.commit()
    assert _count(db_engine, inbox_messages) == 1
    status = _scalar(db_engine, select(inbox_messages.c.status))
    assert status == "PENDING"


def test_inbox_recovery_lease_epoch_fencing_and_mark_processed_last_instruction(db_engine: Engine) -> None:
    harness = _make_harness(db_engine, Path("/tmp/specflow-m3-1-a"))
    now = harness.clock.now()
    message_id, event_id = _insert_synthetic_inbox(
        db_engine,
        source_module="github_integration",
        event_type="WorkflowRequested",
        payload={"invalid": True},
        now=now,
    )
    store = SqlAlchemyInboxWorkerStore(db_engine)
    claimed = store.claim_next("workflow", "worker-a", now, 30)
    assert claimed is not None and claimed.id == message_id
    assert claimed.attempts == 1 and claimed.lease_epoch == 1 and claimed.lease_owner == "worker-a"

    # Heartbeat extends the lease while owned by the same epoch; wrong epoch is rejected.
    assert store.extend_lease(message_id, "worker-a", 1, now + timedelta(seconds=60)) is True
    assert store.extend_lease(message_id, "worker-a", 2, now + timedelta(seconds=60)) is False

    # Simulate crash: lease expires, recovery requeues with backoff, epoch will bump on next claim.
    harness.clock.advance(61)
    report = harness.runtime.maintenance.recover_expired_leases(harness.clock.now())
    assert report.requeued == 1
    assert _scalar(db_engine, select(inbox_messages.c.status)) == "PENDING"
    assert _scalar(db_engine, select(inbox_messages.c.lease_owner)) is None
    next_at = _scalar(db_engine, select(inbox_messages.c.next_attempt_at))
    assert next_at is not None

    # Old lease owner/epoch can no longer mark the message processed.
    with db_engine.begin() as connection:
        participant = SqlAlchemyInboxParticipant(connection)
        assert participant.mark_processed(message_id, "worker-a", 1, harness.clock.now()) is False
        assert participant.mark_processed(message_id, "worker-a", 2, harness.clock.now()) is False

    # New worker claims with a monotonic epoch and processes the message.
    harness.clock.advance(5)
    claimed2 = store.claim_next("workflow", "worker-b", harness.clock.now(), 30)
    assert claimed2 is not None
    assert claimed2.lease_epoch == 2
    assert claimed2.attempts == 2
    with db_engine.begin() as connection:
        participant = SqlAlchemyInboxParticipant(connection)
        assert participant.mark_processed(message_id, "worker-a", 1, harness.clock.now()) is False
        assert participant.mark_processed(message_id, "worker-a", 2, harness.clock.now()) is False
        assert participant.mark_processed(message_id, "worker-b", 2, harness.clock.now()) is True
    # Confirm was the last statement in its transaction.
    assert _scalar(db_engine, select(inbox_messages.c.status)) == "PROCESSED"
    assert _scalar(db_engine, select(inbox_messages.c.processed_at)) is not None
    _ = event_id


def test_business_effects_roll_back_when_final_inbox_mark_processed_loses_lease(db_engine: Engine) -> None:
    harness = _make_harness(db_engine, Path("/tmp/specflow-m3-1-b"))
    now = harness.clock.now()
    message_id, _ = _insert_synthetic_inbox(
        db_engine,
        source_module="github_integration",
        event_type="WorkflowRequested",
        payload={"invalid": True},
        now=now,
    )
    inbox_factory = lambda connection: SqlAlchemyInboxParticipant(connection)  # noqa: E731
    workflow_factory = SqlAlchemyWorkflowUnitOfWorkFactory(db_engine, inbox_factory)

    class _LeaseLosingHandler:
        def handle(self, message: Any, lease: Any) -> None:
            from specflow.workflow.domain.model import WorkflowRun
            from specflow.workflow.domain.value_objects import CycleNumber, WorkflowLimits, WorkflowRunId

            uow = workflow_factory.create()
            uow.begin()
            try:
                run = WorkflowRun.create_received(
                    workflow_run_id=WorkflowRunId(uuid4()),
                    repository_id=999,
                    issue_number=1,
                    source_intake_id=None,
                    source_delivery_id=None,
                    request_event_id=uuid4(),
                    request_idempotency_key="lease-losing-run",
                    scope_id=uuid4(),
                    correlation_id="corr",
                    cycle=CycleNumber(1),
                    previous_workflow_run_id=None,
                    limits=WorkflowLimits(),
                    now=now,
                )
                run.transition(WorkflowState.ANALYZING, "WorkflowRequested", now)
                uow.save_workflow(run, created=True)
                # Stale owner: conditional mark_processed returns False => rollback entire transaction.
                if not uow.inbox.mark_processed(message.id, "stale-owner", lease.epoch, now):
                    raise LeaseLostError("lease lost before confirmation")
                uow.commit()
            except Exception:
                uow.rollback()
                raise

    worker = InboxWorker(
        store=SqlAlchemyInboxWorkerStore(db_engine),
        handler=_LeaseLosingHandler(),
        consumer_name="workflow",
        worker_id="worker-x",
        clock=harness.clock,
        logger=harness.runtime.logger,
        metrics=harness.metrics,
    )
    assert worker.run_once() is True
    assert _count(db_engine, workflow_runs_table) == 0
    row_status = _scalar(db_engine, select(inbox_messages.c.status).where(inbox_messages.c.id == message_id))
    assert row_status == "PROCESSING"
    assert _count(db_engine, workflow_outbox_events) == 0


def test_retries_exhaustion_to_dead_letter_and_idempotent_audited_replay(db_engine: Engine) -> None:
    harness = _make_harness(db_engine, Path("/tmp/specflow-m3-1-c"), inbox_max_attempts=3)
    clock = harness.clock
    message_id, _ = _insert_synthetic_inbox(
        db_engine,
        source_module="github_integration",
        event_type="WorkflowRequested",
        payload={},
        now=clock.now(),
        max_attempts=3,
    )

    class _AlwaysTransient:
        def handle(self, message: Any, lease: Any) -> None:
            raise TransientMessageError("temporary")

    worker = InboxWorker(
        store=SqlAlchemyInboxWorkerStore(db_engine),
        handler=_AlwaysTransient(),
        consumer_name="workflow",
        worker_id="worker-t",
        clock=clock,
        logger=harness.runtime.logger,
        metrics=harness.metrics,
        retry_policy=__import__("specflow.event_delivery.application.contracts", fromlist=["RetryPolicy"]).RetryPolicy(
            base_seconds=1.0, cap_seconds=5.0, max_attempts=3, jitter_ratio=0.0
        ),
    )
    for _ in range(3):
        assert worker.run_once() is True
        clock.advance(10)
    assert (
        _scalar(db_engine, select(inbox_messages.c.status).where(inbox_messages.c.id == message_id)) == "DEAD_LETTERED"
    )
    letter = _scalar(db_engine, select(dead_letters.c.id))
    assert letter is not None
    assert _scalar(db_engine, select(dead_letters.c.failure_code)) == "RETRIES_EXHAUSTED"
    assert _count(db_engine, dead_letters) == 1

    report = harness.runtime.maintenance.reconcile(now=clock.now(), outbox_max_age_seconds=10.0)
    assert report.dead_letters_unresolved == 1
    assert "dead_letters_unresolved" in report.alerts

    with pytest.raises(PermissionError):
        harness.runtime.maintenance.replay_dead_letter(
            dead_letter_id=UUID(str(letter)),
            actor_id="agent-1",
            actor_roles=["coding_agent"],
            idempotency_key="replay-1",
            now=clock.now(),
        )
    with db_engine.connect() as connection:
        rejected_actions = (
            connection.execute(
                select(eventing_audit_log.c.action).where(eventing_audit_log.c.action == "dead_letter_replay_rejected")
            )
            .scalars()
            .all()
        )
    assert rejected_actions == ["dead_letter_replay_rejected"]
    replayed = harness.runtime.maintenance.replay_dead_letter(
        dead_letter_id=UUID(str(letter)),
        actor_id="operator-1",
        actor_roles=["operator"],
        idempotency_key="replay-1",
        now=clock.now(),
    )
    assert replayed.replayed is True and replayed.already_replayed is False
    assert _scalar(db_engine, select(inbox_messages.c.status).where(inbox_messages.c.id == message_id)) == "PENDING"
    assert _scalar(db_engine, select(dead_letters.c.replayed_at)) is not None
    assert _scalar(db_engine, select(dead_letters.c.replay_count)) == 1
    assert _count(db_engine, eventing_audit_log) == 2
    assert _count(db_engine, replay_commands) == 1

    replay2 = harness.runtime.maintenance.replay_dead_letter(
        dead_letter_id=UUID(str(letter)),
        actor_id="operator-1",
        actor_roles=["operator"],
        idempotency_key="replay-1",
        now=clock.now() + timedelta(seconds=5),
    )
    assert replay2.replayed is True and replay2.already_replayed is False
    assert _count(db_engine, eventing_audit_log) == 2
    assert _count(db_engine, replay_commands) == 1

    other_letter = uuid4()
    with db_engine.begin() as connection:
        connection.execute(
            insert(dead_letters).values(
                id=other_letter,
                inbox_message_id=uuid4(),
                consumer_name="workflow",
                source_module="github_integration",
                source_event_id=uuid4(),
                event_type="UnknownEvent",
                schema_version="1",
                payload={},
                failure_code="PERMANENT_ERROR",
                failure_message="other",
                attempts=1,
                failed_at=clock.now(),
                replay_count=0,
            )
        )
    with pytest.raises(ReplayConflictError):
        harness.runtime.maintenance.replay_dead_letter(
            dead_letter_id=other_letter,
            actor_id="operator-1",
            actor_roles=["operator"],
            idempotency_key="replay-1",
            now=clock.now(),
        )
    with pytest.raises(ReplayConflictError):
        harness.runtime.maintenance.replay_dead_letter(
            dead_letter_id=UUID(str(letter)),
            actor_id="operator-2",
            actor_roles=["operator"],
            idempotency_key="replay-1",
            now=clock.now(),
        )
    assert _count(db_engine, eventing_audit_log) == 2
    assert _count(db_engine, replay_commands) == 1


def test_permanent_message_error_dead_letters_and_replay_restores_pending(db_engine: Engine) -> None:
    harness = _make_harness(db_engine, Path("/tmp/specflow-m3-1-d"))
    message_id, _ = _insert_synthetic_inbox(
        db_engine,
        source_module="github_integration",
        event_type="UnknownEventType",
        payload={},
        now=harness.clock.now(),
    )
    assert harness.runtime.inbox_worker.run_once() is True
    assert (
        _scalar(db_engine, select(inbox_messages.c.status).where(inbox_messages.c.id == message_id)) == "DEAD_LETTERED"
    )
    letter = _scalar(db_engine, select(dead_letters.c.id))
    assert letter is not None
    assert _scalar(db_engine, select(dead_letters.c.failure_code)) == "PERMANENT_ERROR"
    result = harness.runtime.maintenance.replay_dead_letter(
        dead_letter_id=UUID(str(letter)),
        actor_id="maintainer-1",
        actor_roles=["maintainer"],
        idempotency_key="replay-perm",
        now=harness.clock.now(),
    )
    assert result.replayed is True
    assert _scalar(db_engine, select(inbox_messages.c.status)) == "PENDING"


# ============================================================================
# Workflow Orchestrator
# ============================================================================


def test_workflow_intake_creates_sdd_scope_workflow_step_outbox_and_is_idempotent(
    db_engine: Engine, tmp_path: Path
) -> None:
    harness = _make_harness(db_engine, tmp_path)
    event_id = _seed_workflow_outbox(db_engine, harness.clock.now())
    _drain(harness)

    workflow_id = _workflow_id_for(db_engine)
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "ANALYZING"
    assert view.cycle == 1
    assert view.scope_id == _scope_id_for()
    assert view.request_event_id == event_id
    assert len(view.steps) == 1
    assert view.steps[0].step_name == "analyze"
    assert view.steps[0].state == "PENDING"
    assert view.steps[0].attempt == 1

    # SDD scope was created through the real M2 engine (no direct persistence access).
    assert _scalar(db_engine, select(func.count()).select_from(text("specification.scopes"))) == 1
    with db_engine.connect() as connection:
        transitions = connection.execute(
            select(workflow_transitions.c.from_state, workflow_transitions.c.to_state)
        ).all()
    assert ("RECEIVED", "ANALYZING") in transitions
    events = _workflow_events(db_engine, workflow_id)
    assert "WorkflowStarted" in events
    assert "StepScheduled" in events

    # Redelivery with a different event id but same idempotency key is an idempotent duplicate.
    with db_engine.connect() as connection:
        payload_row = connection.execute(select(M1_OUTBOX.c.payload)).scalar_one()
    assert isinstance(payload_row, dict)
    _insert_synthetic_inbox(
        db_engine,
        source_module="github_integration",
        event_type="WorkflowRequested",
        payload=payload_row,
        now=harness.clock.now(),
    )
    assert harness.runtime.inbox_worker.run_once() is True
    assert _count(db_engine, workflow_runs_table) == 1
    assert _scalar(db_engine, select(func.count()).select_from(text("specification.scopes"))) == 1

    # Another intake for the same repository/issue is rejected as duplicate while a workflow is active.
    _seed_workflow_outbox(
        db_engine,
        harness.clock.now(),
        idempotency_key="wf-idem-2",
        aggregate_id=uuid4(),
    )
    _drain(harness)
    assert _count(db_engine, workflow_runs_table) == 1
    assert _scalar(db_engine, select(func.count()).select_from(text("specification.scopes"))) == 1
    assert _count(db_engine, inbox_messages) == 3


def test_workflow_transitions_driven_by_real_m2_events_and_artifact_scope_cache(
    db_engine: Engine, tmp_path: Path
) -> None:
    class _CountingSddPort:
        def __init__(self, inner: SpecificationEngineSddPort) -> None:
            self.inner = inner
            self.get_artifact_calls: list[UUID] = []
            self.create_scope_calls = 0

        def create_scope(self, **kwargs: Any) -> UUID:
            self.create_scope_calls += 1
            return self.inner.create_scope(**kwargs)

        def get_artifact_scope(self, artifact_id: UUID) -> tuple[UUID, str] | None:
            self.get_artifact_calls.append(artifact_id)
            return self.inner.get_artifact_scope(artifact_id)

    clock = MutableClock()
    gateway = InMemoryApprovalGateway()
    spec = SpecificationEngine(
        uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(db_engine),
        content_store=FileSystemContentStore(tmp_path / "content"),
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=gateway,
        semantic_analysis=None,
        clock=clock,
        id_generator=Uuid4Generator(),
    )
    spec.seed_builtin_configuration()
    sdd_port = _CountingSddPort(SpecificationEngineSddPort(spec))
    runtime = build_workflow_runtime(
        engine=db_engine,
        specification_engine=spec,
        sdd_port=sdd_port,
        clock=clock,
        id_generator=Uuid4Generator(),
        worker_id="worker-cache",
        auto_start_maintenance=False,
    )
    harness = Harness(db_engine, spec, gateway, clock, runtime, runtime.metrics)
    workflow_id = _create_workflow(harness)
    workflow = runtime.orchestrator.get_workflow(workflow_id)
    scope_id = workflow.scope_id

    # Functional validated while ANALYZING drives ANALYZING -> SPECIFYING -> AWAITING_SPEC_APPROVAL.
    functional = _propose(harness, scope_id, ArtifactType.FUNCTIONAL_SPECIFICATION, functional_content(), "functional")
    validation = _validate(harness, functional, "validate-functional")
    assert validation.outcome == "PASSED"
    _drain(harness)
    state = runtime.orchestrator.get_workflow(workflow_id).state
    assert state == "AWAITING_SPEC_APPROVAL"
    assert "WorkflowSuspended" in _workflow_events(db_engine, workflow_id)
    assert sdd_port.get_artifact_calls == [functional.artifact_id]
    assert _count(db_engine, artifact_scope_index) == 1

    # Functional approved via real M2 -> ArtifactApproved -> ARCHITECTING; cache avoids any extra GetArtifact.
    clock.advance(1)
    applied = _approve(harness, functional, "functional")
    assert applied.outcome == "APPROVED"
    _drain(harness)
    view = runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "ARCHITECTING"
    assert view.steps[-1].step_name == "architect"
    assert "WorkflowResumed" in _workflow_events(db_engine, workflow_id)
    assert sdd_port.get_artifact_calls.count(functional.artifact_id) == 1
    assert _count(db_engine, artifact_scope_index) == 1

    # Architecture validated -> PLANNING.
    clock.advance(1)
    architecture = _propose(
        harness,
        scope_id,
        ArtifactType.ARCHITECTURE_DOCUMENT,
        architecture_content(),
        "architecture",
        caller_role="architecture_agent",
    )
    _validate(harness, architecture, "validate-architecture", role="architecture_agent")
    _drain(harness)
    assert runtime.orchestrator.get_workflow(workflow_id).state == "PLANNING"
    assert runtime.orchestrator.get_workflow(workflow_id).steps[-1].step_name == "plan"
    assert _count(db_engine, artifact_scope_index) == 2

    # Plan validated -> AWAITING_PLAN_APPROVAL -> approved -> IMPLEMENTING.
    clock.advance(1)
    plan = _propose(
        harness, scope_id, ArtifactType.IMPLEMENTATION_PLAN, plan_content(), "plan", caller_role="planning_agent"
    )
    _validate(harness, plan, "validate-plan", role="planning_agent")
    _drain(harness)
    assert runtime.orchestrator.get_workflow(workflow_id).state == "AWAITING_PLAN_APPROVAL"
    clock.advance(1)
    _approve(harness, plan, "plan", role="planning_agent")
    _drain(harness)
    assert runtime.orchestrator.get_workflow(workflow_id).state == "IMPLEMENTING"
    assert runtime.orchestrator.get_workflow(workflow_id).steps[-1].step_name == "implement"
    assert _count(db_engine, artifact_scope_index) == 3
    assert all(
        sdd_port.get_artifact_calls.count(aid) == 1
        for aid in (functional.artifact_id, architecture.artifact_id, plan.artifact_id)
    )


def test_m2_staleness_and_revocation_events_escalate_active_workflow(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    clock = harness.clock
    workflow_id = _create_workflow(harness)
    scope_id = harness.runtime.orchestrator.get_workflow(workflow_id).scope_id
    functional = _advance_functional_await_approval(harness, scope_id, key="func")
    _approve(harness, functional, "func")
    _drain(harness)
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "ARCHITECTING"

    # Revoking the approved binding produces ApprovalBindingInvalidated -> ESCALATED.
    clock.advance(1)
    harness.spec.revoke_approval(
        RevokeApprovalCommand(
            artifact_id=functional.artifact_id,
            version_id=functional.version_id,
            caller=caller_model(
                "maintainer",
                kind=__import__("specflow.specification.domain.value_objects", fromlist=["ActorKind"]).ActorKind.HUMAN,
            ),
            reason="withdrawn",
            idempotency_key="revoke-func",
        )
    )
    _drain(harness)
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "ESCALATED"
    assert view.escalation_reason == "APPROVAL_BINDING_REVOKED"
    assert "WorkflowEscalated" in _workflow_events(db_engine, workflow_id)


def test_synthetic_approval_events_gates_rejections_expiration_and_resume(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    clock = harness.clock
    workflow_id = _create_workflow(harness)
    scope_id = harness.runtime.orchestrator.get_workflow(workflow_id).scope_id
    functional = _advance_functional_await_approval(harness, scope_id)
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "AWAITING_SPEC_APPROVAL"

    # ApprovalRequested causes no transition.
    _deliver_synthetic_approval(
        harness,
        "ApprovalRequested",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=workflow_id, gate_key="SPEC"),
    )
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "AWAITING_SPEC_APPROVAL"

    # Rejection by ARTIFACT scope target returns to SPECIFYING.
    _deliver_synthetic_approval(
        harness,
        "ApprovalRejected",
        _approval_payload(target_type="ARTIFACT", scope_id=scope_id),
    )
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "SPECIFYING"

    # A revised functional artifact validation re-enters the gate before approval can be granted.
    clock.advance(1)
    functional_v2 = _propose(
        harness,
        scope_id,
        ArtifactType.FUNCTIONAL_SPECIFICATION,
        functional_content([requirement("REQ-001"), requirement("REQ-002")]),
        "func-2",
        artifact_id=functional.artifact_id,
    )
    validation_v2 = _validate(harness, functional_v2, "validate-func-2")
    assert validation_v2.outcome == "PASSED"
    _drain(harness)
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "AWAITING_SPEC_APPROVAL"

    # Gate granted via synthetic WORKFLOW_GATE -> ARCHITECTING.
    _deliver_synthetic_approval(
        harness,
        "ApprovalGranted",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=workflow_id, gate_key="SPEC"),
    )
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "ARCHITECTING"

    # Approve the revised functional version so downstream validation sees a fresh approved dependency.
    clock.advance(1)
    _approve(harness, functional_v2, "func-2")
    _drain(harness)
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "ARCHITECTING"

    # Architecture -> PLANNING -> plan validated -> AWAITING_PLAN_APPROVAL.
    clock.advance(1)
    architecture = _propose(
        harness,
        scope_id,
        ArtifactType.ARCHITECTURE_DOCUMENT,
        architecture_content(),
        "arch-gate",
        caller_role="architecture_agent",
    )
    architecture_validation = _validate(harness, architecture, "validate-arch-gate", role="architecture_agent")
    assert architecture_validation.outcome == "PASSED"
    _drain(harness)
    plan = _propose(
        harness, scope_id, ArtifactType.IMPLEMENTATION_PLAN, plan_content(), "plan-gate", caller_role="planning_agent"
    )
    _validate(harness, plan, "validate-plan-gate", role="planning_agent")
    _drain(harness)
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "AWAITING_PLAN_APPROVAL"

    # Reject plan -> PLANNING.
    _deliver_synthetic_approval(
        harness,
        "ApprovalRejected",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=workflow_id, gate_key="PLAN"),
    )
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "PLANNING"

    # A revised plan validation re-enters the plan gate; then a gate grant moves to IMPLEMENTING.
    clock.advance(1)
    revised_plan = plan_content()
    revised_plan["summary"] = "Implement widget configuration v2"
    plan_v2 = _propose(
        harness,
        scope_id,
        ArtifactType.IMPLEMENTATION_PLAN,
        revised_plan,
        "plan-gate-2",
        caller_role="planning_agent",
        artifact_id=plan.artifact_id,
    )
    plan_v2_validation = _validate(harness, plan_v2, "validate-plan-gate-2", role="planning_agent")
    assert plan_v2_validation.outcome == "PASSED"
    _drain(harness)
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "AWAITING_PLAN_APPROVAL"

    # Grant plan via synthetic gate -> IMPLEMENTING.
    _deliver_synthetic_approval(
        harness,
        "ApprovalGranted",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=workflow_id, gate_key="PLAN"),
    )
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "IMPLEMENTING"

    # Expiration on a live workflow escalates.
    _deliver_synthetic_approval(
        harness,
        "ApprovalExpired",
        _approval_payload(target_type="ARTIFACT", scope_id=scope_id),
    )
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "ESCALATED"
    assert view.escalation_reason == "APPROVAL_EXPIRED"

    # Gate granted on ESCALATED with RESUME_PLANNING resumes to PLANNING.
    _deliver_synthetic_approval(
        harness,
        "ApprovalGranted",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=workflow_id, gate_key="RESUME_PLANNING"),
    )
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "PLANNING"
    active_steps = [step for step in view.steps if step.state in {"PENDING", "LEASED"}]
    assert len(active_steps) == 1
    assert active_steps[0].step_name == "plan"

    # Revocation escalates again.
    _deliver_synthetic_approval(
        harness,
        "ApprovalRevoked",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=workflow_id, gate_key="PLAN"),
    )
    assert harness.runtime.orchestrator.get_workflow(workflow_id).state == "ESCALATED"
    assert harness.runtime.orchestrator.get_workflow(workflow_id).escalation_reason == "APPROVAL_REVOKED"


def test_commands_cancel_rerun_resume_abandon_authorization_and_idempotency(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    clock = harness.clock
    workflow_id = _create_workflow(harness)
    orchestrator = harness.runtime.orchestrator
    initial = orchestrator.get_workflow(workflow_id)

    agent_caller = CallerModel(kind="AGENT", role="coding_agent", actor_id="agent-1")
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.cancel_workflow(
            CancelWorkflowCommand(
                workflow_id=workflow_id,
                reason="nope",
                caller=agent_caller,
                idempotency_key="unauth-cancel",
            )
        )
    human_plain = CallerModel(kind="HUMAN", role="human", actor_id="human-1")
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.cancel_workflow(
            CancelWorkflowCommand(
                workflow_id=workflow_id,
                reason="nope",
                caller=human_plain,
                idempotency_key="unauth-cancel-2",
            )
        )
    maintainer = CallerModel(kind="HUMAN", role="maintainer", actor_id="maint-1")
    with pytest.raises(WorkflowConflictError):
        orchestrator.cancel_workflow(
            CancelWorkflowCommand(
                workflow_id=workflow_id,
                reason="stop",
                caller=maintainer,
                idempotency_key="cancel-wrong-version",
                expected_version=initial.revision + 99,
            )
        )
    cancel_cmd = CancelWorkflowCommand(
        workflow_id=workflow_id,
        reason="stop",
        caller=maintainer,
        idempotency_key="cancel-1",
        expected_version=initial.revision,
    )
    cancelled = orchestrator.cancel_workflow(cancel_cmd)
    assert cancelled.state == "CANCELLED"
    assert cancelled.revision > initial.revision
    view = orchestrator.get_workflow(workflow_id)
    assert view.state == "CANCELLED"
    assert view.terminal_reason == "stop"
    assert view.terminal_at is not None
    assert all(step.state == "CANCELLED" for step in view.steps)
    assert "WorkflowCancelled" in _workflow_events(db_engine, workflow_id)
    transition_count = _count(db_engine, workflow_transitions)

    # Idempotent replay with same key/payload returns same result without new transition.
    replay = orchestrator.cancel_workflow(cancel_cmd)
    assert replay == cancelled
    assert _count(db_engine, workflow_transitions) == transition_count
    with pytest.raises(IdempotencyConflictError):
        orchestrator.cancel_workflow(
            CancelWorkflowCommand(
                workflow_id=workflow_id,
                reason="different",
                caller=maintainer,
                idempotency_key="cancel-1",
            )
        )

    # Rerun from terminal creates a new cycle and keeps a single active workflow.
    operator = CallerModel(kind="HUMAN", role="operator", actor_id="op-1")
    rerun_cmd = RerunWorkflowCommand(
        previous_workflow_id=workflow_id,
        caller=operator,
        idempotency_key="rerun-1",
    )
    rerun = orchestrator.rerun_workflow(rerun_cmd)
    assert rerun.created is True
    assert rerun.cycle == 2
    assert rerun.state == "ANALYZING"
    assert rerun.previous_workflow_run_id == workflow_id
    assert orchestrator.rerun_workflow(rerun_cmd) == rerun
    rerun_id = rerun.workflow_id
    assert orchestrator.get_workflow(rerun_id).cycle == 2
    with pytest.raises(WorkflowConflictError):
        orchestrator.rerun_workflow(
            RerunWorkflowCommand(
                previous_workflow_id=workflow_id,
                caller=operator,
                idempotency_key="rerun-2",
            )
        )
    with pytest.raises(InvalidTransitionError):
        orchestrator.rerun_workflow(
            RerunWorkflowCommand(
                previous_workflow_id=rerun_id,
                caller=operator,
                idempotency_key="rerun-non-terminal",
            )
        )

    # Escalation commands on a separate issue workflow.
    issue2_workflow = _create_workflow(
        harness,
        repository_id=101,
        issue_number=8,
        idempotency_key="wf-idem-issue-8",
        correlation_id="corr-issue-8",
    )
    _deliver_synthetic_approval(
        harness,
        "ApprovalExpired",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=issue2_workflow, gate_key="PLAN"),
    )
    assert orchestrator.get_workflow(issue2_workflow).state == "ESCALATED"
    resume_cmd = ResumeEscalationCommand(
        workflow_id=issue2_workflow,
        target_state="PLANNING",
        caller=maintainer,
        idempotency_key="resume-1",
    )
    resumed = orchestrator.resume_escalation(resume_cmd)
    assert resumed.state == "PLANNING"
    resumed_view = orchestrator.get_workflow(issue2_workflow)
    active_steps = [step for step in resumed_view.steps if step.state in {"PENDING", "LEASED"}]
    assert len(active_steps) == 1
    assert active_steps[0].step_name == "plan"
    assert orchestrator.resume_escalation(resume_cmd) == resumed
    with pytest.raises(InvalidTransitionError):
        orchestrator.abandon_workflow(
            AbandonWorkflowCommand(
                workflow_id=issue2_workflow,
                reason="not escalated",
                caller=maintainer,
                idempotency_key="abandon-not-escalated",
            )
        )
    _deliver_synthetic_approval(
        harness,
        "ApprovalRevoked",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=issue2_workflow, gate_key="PLAN"),
    )
    abandoned = orchestrator.abandon_workflow(
        AbandonWorkflowCommand(
            workflow_id=issue2_workflow,
            reason="manual abandon",
            caller=maintainer,
            idempotency_key="abandon-1",
        )
    )
    assert abandoned.state == "FAILED"
    view2 = orchestrator.get_workflow(issue2_workflow)
    assert view2.state == "FAILED"
    assert view2.terminal_reason == "manual abandon"
    assert "WorkflowFailed" in _workflow_events(db_engine, issue2_workflow)
    # SYSTEM actors are not authorized for human orchestration commands in M3.1.
    workflow_sys = _create_workflow(
        harness,
        repository_id=101,
        issue_number=12,
        idempotency_key="wf-idem-issue-12",
        correlation_id="corr-issue-12",
    )
    system_caller_model = CallerModel(kind="SYSTEM", role="system", actor_id="sys-1")
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.cancel_workflow(
            CancelWorkflowCommand(
                workflow_id=workflow_sys,
                reason="system stop",
                caller=system_caller_model,
                idempotency_key="cancel-sys",
            )
        )
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.rerun_workflow(
            RerunWorkflowCommand(
                previous_workflow_id=issue2_workflow,
                caller=system_caller_model,
                idempotency_key="rerun-sys",
            )
        )
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.resume_escalation(
            ResumeEscalationCommand(
                workflow_id=workflow_sys,
                target_state="PLANNING",
                caller=system_caller_model,
                idempotency_key="resume-sys",
            )
        )
    with pytest.raises(UnauthorizedWorkflowActorError):
        orchestrator.abandon_workflow(
            AbandonWorkflowCommand(
                workflow_id=workflow_sys,
                reason="system abandon",
                caller=system_caller_model,
                idempotency_key="abandon-sys",
            )
        )
    _ = clock


def test_step_service_retries_backoff_lease_recovery_fencing_and_escalation(db_engine: Engine, tmp_path: Path) -> None:
    class _ScriptedExecutor:
        def __init__(self) -> None:
            self.calls = 0
            self.outcomes: list[StepExecutionResult] = []
            self.seen: list[StepExecutionRequest] = []

        def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
            self.calls += 1
            self.seen.append(request)
            if self.outcomes:
                return self.outcomes.pop(0)
            return StepExecutionResult(outcome=StepExecutorOutcome.SUCCEEDED, executor_ref=f"ok-{self.calls}")

    clock = MutableClock()
    executor = _ScriptedExecutor()
    step_config = WorkflowStepServiceConfig(
        lease_ttl_seconds=10,
        heartbeat_interval_seconds=60.0,
        retry_policy=StepRetryPolicy(base_seconds=1.0, cap_seconds=4.0, jitter_ratio=0.0),
    )
    harness = _make_harness(
        db_engine,
        tmp_path,
        clock=clock,
        executor=executor,
        workflow_config=WorkflowConfig(max_attempts_per_step=3),
        step_config=step_config,
        worker_id="step-worker-1",
    )
    workflow_id = _create_workflow(harness)
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.steps[0].state == "PENDING"

    # First transient error schedules retry with backoff; not claimable before due time.
    executor.outcomes.append(StepExecutionResult(outcome=StepExecutorOutcome.TRANSIENT_ERROR, error_code="E_TEMP"))
    assert harness.runtime.step_service.run_once() is True
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.steps[0].state == "PENDING"
    assert view.steps[0].attempt == 2
    assert view.steps[0].last_error_code == "E_TEMP"
    assert view.steps[0].next_attempt_at is not None
    assert harness.runtime.step_service.run_once() is False
    assert harness.metrics.counter("workflow_step_retries_total") == 1
    assert "StepAttemptRecorded" in _workflow_events(db_engine, workflow_id)

    # After backoff, second attempt succeeds; append-only attempts history retained.
    clock.advance(2)
    assert harness.runtime.step_service.run_once() is True
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.steps[0].state == "SUCCEEDED"
    assert view.steps[0].attempt == 2
    assert [attempt.status for attempt in view.steps[0].attempts] == ["FAILED", "SUCCEEDED"]
    assert view.steps[0].lease_owner is None
    assert harness.metrics.counter("workflow_steps_succeeded_total") == 1

    # Lease expiration + recovery + stale worker fencing on a second workflow.
    workflow2 = _create_workflow(
        harness,
        issue_number=9,
        idempotency_key="wf-idem-issue-9",
        correlation_id="corr-issue-9",
    )
    view2 = harness.runtime.orchestrator.get_workflow(workflow2)
    step_id = view2.steps[0].id
    inbox_factory = lambda connection: SqlAlchemyInboxParticipant(connection)  # noqa: E731
    uow_factory = SqlAlchemyWorkflowUnitOfWorkFactory(db_engine, inbox_factory)
    uow = uow_factory.create()
    uow.begin()
    try:
        now = clock.now()
        claim = uow.find_claimable_step(now)
        assert claim is not None
        run = uow.get_workflow(WorkflowRunId(claim[0]).value, for_update=True)
        assert run is not None
        claimed_step = run.claim_step(WorkflowStepId(claim[1]), "old-worker", now, 10)
        original_epoch = claimed_step.lease_epoch
        uow.save_workflow(run, created=False)
        uow.commit()
    except Exception:
        uow.rollback()
        raise
    assert original_epoch == 1

    # Heartbeat extends lease; wrong epoch is rejected.
    clock.advance(5)
    assert harness.runtime.step_service.heartbeat_step(step_id, 1) is False  # different worker id
    uow = uow_factory.create()
    uow.begin()
    try:
        run = uow.get_workflow(WorkflowRunId(workflow2).value, for_update=True)
        assert run is not None
        assert run.heartbeat_step(WorkflowStepId(step_id), "old-worker", original_epoch, clock.now(), 10) is True
        existing_epoch = run.find_step(WorkflowStepId(step_id)).lease_epoch
        assert existing_epoch == original_epoch
        uow.save_workflow(run, created=False)
        uow.commit()
    except Exception:
        uow.rollback()
        raise

    # Advance beyond the extended lease -> recovery requeues the step.
    clock.advance(20)
    recovered = harness.runtime.step_service.recover_expired_steps(now=clock.now())
    assert recovered == 1
    view2 = harness.runtime.orchestrator.get_workflow(workflow2)
    assert view2.steps[0].state == "PENDING"
    assert view2.steps[0].attempt == 2
    assert view2.steps[0].last_error_code == "LEASE_EXPIRED"
    assert view2.steps[0].lease_epoch == 1

    # Stale worker result (old lease epoch) is fenced and rolled back.
    # Use a fresh service with the old worker id trying to complete with its stale epoch.
    fresh_worker = WorkflowStepService(
        uow_factory=uow_factory,
        executor=_ScriptedExecutor(),
        clock=clock,
        id_generator=Uuid4Generator(),
        logger=harness.runtime.logger,
        metrics=harness.metrics,
        config=step_config,
        worker_id="old-worker",
    )
    fresh_worker._record_result(  # noqa: SLF001
        UUID(str(workflow2)),
        step_id,
        original_epoch,
        StepExecutionResult(outcome=StepExecutorOutcome.SUCCEEDED, executor_ref="stale-result"),
    )
    view2 = harness.runtime.orchestrator.get_workflow(workflow2)
    assert view2.steps[0].state == "PENDING"
    assert view2.steps[0].attempt == 2
    assert not any(event for event in _workflow_events(db_engine, workflow2) if event == "WorkflowCompleted")
    assert harness.metrics.counter("workflow_step_lease_lost_total") == 1

    # New worker claims attempt 2 with monotonic epoch and succeeds.
    clock.advance(5)
    assert harness.runtime.step_service.run_once() is True
    view2 = harness.runtime.orchestrator.get_workflow(workflow2)
    assert view2.steps[0].state == "SUCCEEDED"
    assert view2.steps[0].attempt == 2
    assert view2.steps[0].lease_epoch == 2
    assert len(view2.steps[0].attempts) == 2

    # Retries exhausted -> workflow ESCALATED (or FAILED fallback).
    class _AlwaysTransient:
        def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
            return StepExecutionResult(outcome=StepExecutorOutcome.TRANSIENT_ERROR, error_code="E_DOWN")

    harness2 = _make_harness(
        db_engine,
        tmp_path,
        clock=clock,
        executor=_AlwaysTransient(),
        workflow_config=WorkflowConfig(max_attempts_per_step=2),
        step_config=step_config,
        worker_id="step-worker-2",
    )
    workflow3 = _create_workflow(
        harness2,
        issue_number=10,
        idempotency_key="wf-idem-issue-10",
        correlation_id="corr-issue-10",
    )
    assert harness2.runtime.step_service.run_once() is True
    clock.advance(2)
    assert harness2.runtime.step_service.run_once() is True
    view3 = harness2.runtime.orchestrator.get_workflow(workflow3)
    assert view3.steps[0].state == "FAILED"
    assert view3.state == "ESCALATED"
    assert view3.escalation_reason == "STEP_RETRIES_EXHAUSTED"
    assert "WorkflowEscalated" in _workflow_events(db_engine, workflow3)

    # Permanent error -> workflow FAILED.
    class _PermanentError:
        def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
            return StepExecutionResult(outcome=StepExecutorOutcome.PERMANENT_ERROR, error_code="POLICY_DENIED")

    harness3 = _make_harness(
        db_engine,
        tmp_path,
        clock=clock,
        executor=_PermanentError(),
        step_config=step_config,
        worker_id="step-worker-3",
    )
    workflow4 = _create_workflow(
        harness3,
        issue_number=11,
        idempotency_key="wf-idem-issue-11",
        correlation_id="corr-issue-11",
    )
    assert harness3.runtime.step_service.run_once() is True
    view4 = harness3.runtime.orchestrator.get_workflow(workflow4)
    assert view4.state == "FAILED"
    assert view4.terminal_reason == "POLICY_DENIED"
    assert view4.steps[0].state == "FAILED"
    assert "WorkflowFailed" in _workflow_events(db_engine, workflow4)


def test_step_heartbeat_thread_extends_lease_during_long_execution(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    heartbeat_calls = 0

    class _SlowExecutor:
        def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
            nonlocal heartbeat_calls
            time.sleep(0.25)
            heartbeat_calls += 1
            return StepExecutionResult(outcome=StepExecutorOutcome.SUCCEEDED, executor_ref="slow-ok")

    step_config = WorkflowStepServiceConfig(
        lease_ttl_seconds=5,
        heartbeat_interval_seconds=0.05,
        retry_policy=StepRetryPolicy(base_seconds=1.0, cap_seconds=2.0, jitter_ratio=0.0),
    )
    harness = _make_harness(
        db_engine,
        tmp_path,
        clock=clock,
        executor=_SlowExecutor(),
        step_config=step_config,
        worker_id="heartbeat-worker",
    )
    workflow_id = _create_workflow(harness)
    assert harness.runtime.step_service.run_once() is True
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.steps[0].state == "SUCCEEDED"
    assert heartbeat_calls == 1


def test_reconciliation_detects_blocked_workflow_step(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    workflow_id = _create_workflow(harness)
    assert harness.runtime.step_service.reconcile_blocked_workflows(now=harness.clock.now()) == []
    blocked = harness.runtime.step_service.reconcile_blocked_workflows(
        now=harness.clock.now() + timedelta(seconds=600),
        stalled_after_seconds=300,
    )
    assert blocked == [workflow_id]
    assert harness.metrics.snapshot()["gauges"]["workflows_blocked"] == 1.0


def test_workflow_step_claim_uses_skip_locked_under_concurrent_workers(db_engine: Engine, tmp_path: Path) -> None:
    clock = MutableClock()
    harness = _make_harness(
        db_engine,
        tmp_path,
        clock=clock,
        executor=__import__(
            "specflow.workflow.adapters.step_executor", fromlist=["DeterministicStepExecutor"]
        ).DeterministicStepExecutor(),
        worker_id="concurrent-worker",
    )
    for issue in range(20, 26):
        _seed_workflow_outbox(
            db_engine,
            clock.now(),
            issue_number=issue,
            idempotency_key=f"wf-concurrent-{issue}",
            aggregate_id=uuid4(),
        )
    _drain(harness)
    assert _count(db_engine, workflow_runs_table) == 6

    results: list[bool] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(4)

    def _worker() -> None:
        try:
            barrier.wait()
            for _ in range(3):
                results.append(harness.runtime.step_service.run_once())
        except BaseException as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sum(1 for item in results if item) == 6
    assert _count(db_engine, workflow_steps) >= 6
    with db_engine.connect() as connection:
        states = connection.execute(select(workflow_steps.c.state)).scalars().all()
    assert states.count("SUCCEEDED") == 6
    assert _count(db_engine, step_attempts) == 6


def test_sdd_unavailable_retries_then_dlq_and_unknown_artifact_reference_dlq(db_engine: Engine, tmp_path: Path) -> None:
    class _FlakySddPort:
        def __init__(self) -> None:
            self.inner = SpecificationEngineSddPort(
                SpecificationEngine(
                    uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(db_engine),
                    content_store=FileSystemContentStore(tmp_path / "content"),
                    schema_validator=JsonSchema202012Validator(),
                    approval_gateway=InMemoryApprovalGateway(),
                    semantic_analysis=None,
                    clock=MutableClock(),
                    id_generator=Uuid4Generator(),
                )
            )
            self.create_scope_fail = True

        def create_scope(self, **kwargs: Any) -> UUID:
            if self.create_scope_fail:
                raise SddUnavailableError("down")
            return self.inner.create_scope(**kwargs)

        def get_artifact_scope(self, artifact_id: UUID) -> tuple[UUID, str] | None:
            return self.inner.get_artifact_scope(artifact_id)

    harness = _make_harness(
        db_engine,
        tmp_path,
        sdd_port=_FlakySddPort(),
        inbox_max_attempts=2,
        inbox_lease_ttl_seconds=30,
    )
    clock = harness.clock
    _seed_workflow_outbox(db_engine, clock.now(), idempotency_key="unavailable-1")
    assert harness.runtime.relay.run_once().published == 1
    assert harness.runtime.inbox_worker.run_once() is True
    assert _scalar(db_engine, select(inbox_messages.c.status)) == "PENDING"
    assert _scalar(db_engine, select(inbox_messages.c.attempts)) == 1
    clock.advance(10)
    assert harness.runtime.inbox_worker.run_once() is True
    assert _scalar(db_engine, select(inbox_messages.c.status)) == "DEAD_LETTERED"
    assert _count(db_engine, dead_letters) == 1
    assert _count(db_engine, workflow_runs_table) == 0

    # Unknown artifact reference is classified permanent (DLQ), never silently acknowledged.
    harness2 = _make_harness(db_engine, tmp_path, inbox_max_attempts=2)
    unknown_artifact = uuid4()
    _insert_synthetic_inbox(
        db_engine,
        source_module="specification",
        event_type="ArtifactValidated",
        payload={
            "artifact_ref": {
                "artifact_id": str(unknown_artifact),
                "version": 1,
                "content_hash": "sha256:" + "c" * 64,
                "schema_version": 1,
            },
            "version_id": str(uuid4()),
        },
        now=harness2.clock.now(),
    )
    assert harness2.runtime.inbox_worker.run_once() is True
    assert _count(db_engine, dead_letters) == 2


def test_missing_step_executor_leaves_step_pending_without_false_success(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    workflow_id = _create_workflow(harness)
    before = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert before.steps[0].state == "PENDING"
    assert harness.runtime.step_service.run_once() is False
    after = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert after.steps[0].state == "PENDING"
    assert after.steps[0].attempt == 1
    assert after.steps[0].attempts[0].status == "PENDING"
    assert harness.metrics.counter("workflow_step_executor_unavailable_total") == 1
    assert len(after.steps[0].attempts) == 1


def test_max_duration_limit_escalates_workflow_and_cancels_active_step(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(
        db_engine,
        tmp_path,
        workflow_config=WorkflowConfig(max_duration_seconds=5),
    )
    clock = harness.clock
    workflow_id = _create_workflow(harness)
    clock.advance(10)
    assert harness.runtime.step_service.enforce_expired_durations() == 1
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "ESCALATED"
    assert view.escalation_reason == "MAX_DURATION_EXCEEDED"
    assert view.steps[0].state == "CANCELLED"
    assert "WorkflowEscalated" in _workflow_events(db_engine, workflow_id)
    assert harness.metrics.counter("workflows_duration_exceeded_total") == 1
    with db_engine.connect() as connection:
        actors = connection.execute(
            select(workflow_transitions.c.trigger, workflow_transitions.c.actor_id).where(
                workflow_transitions.c.workflow_run_id == workflow_id,
                workflow_transitions.c.to_state == "ESCALATED",
            )
        ).all()
    assert ("MaxDurationExceeded", "workflow_orchestrator") in actors

    # An incoming event after the limit is enforced escalates with MAX_DURATION_EXCEEDED before its own rule.
    workflow2 = _create_workflow(
        harness,
        issue_number=9,
        idempotency_key="wf-idem-duration-2",
        correlation_id="corr-duration-2",
    )
    clock.advance(10)
    _deliver_synthetic_approval(
        harness,
        "ApprovalExpired",
        _approval_payload(target_type="WORKFLOW_GATE", workflow_run_id=workflow2, gate_key="PLAN"),
    )
    view2 = harness.runtime.orchestrator.get_workflow(workflow2)
    assert view2.state == "ESCALATED"
    assert view2.escalation_reason == "MAX_DURATION_EXCEEDED"
    assert view2.steps[0].state == "CANCELLED"


def test_step_success_awaits_external_event_without_fake_completion_or_blocked_alert(
    db_engine: Engine, tmp_path: Path
) -> None:
    class _SuccessExecutor:
        def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
            return StepExecutionResult(outcome=StepExecutorOutcome.SUCCEEDED, executor_ref="step-ok")

    clock = MutableClock()
    tracer = RecordingTracer()
    harness = _make_harness(
        db_engine,
        tmp_path,
        clock=clock,
        executor=_SuccessExecutor(),
        tracer=tracer,
    )
    workflow_id = _create_workflow(harness)
    scope_id = harness.runtime.orchestrator.get_workflow(workflow_id).scope_id
    assert harness.runtime.step_service.run_once() is True
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "ANALYZING"
    assert view.steps[0].step_name == "analyze"
    assert view.steps[0].state == "SUCCEEDED"
    assert "WorkflowCompleted" not in _workflow_events(db_engine, workflow_id)
    assert harness.runtime.step_service.reconcile_blocked_workflows(now=clock.now()) == []

    step_spans = tracer.spans("workflow.step.execute")
    assert len(step_spans) == 1
    assert step_spans[0].attributes["step_name"] == "analyze"
    assert step_spans[0].attributes["lease_epoch"] == 1
    assert step_spans[0].attributes["workflow_run_id"] == str(workflow_id)
    assert step_spans[0].attributes["correlation_id"] == "corr-wf-1"
    assert step_spans[0].attributes["outcome"] == "SUCCEEDED"
    transition_spans = tracer.spans("workflow.transition")
    assert any(
        span.attributes.get("from_state") == "RECEIVED" and span.attributes.get("to_state") == "ANALYZING"
        for span in transition_spans
    )
    assert all(span.attributes.get("workflow_run_id") == str(workflow_id) for span in transition_spans)
    relay_spans = tracer.spans("event.relay")
    assert any(
        span.attributes.get("correlation_id") == "corr-wf-1" and span.attributes.get("outcome") == "published"
        for span in relay_spans
    )
    claim_spans = tracer.spans("event.inbox.claim")
    assert any(span.attributes.get("lease_epoch") == 1 for span in claim_spans)
    consume_spans = tracer.spans("event.consume")
    assert any(
        span.attributes.get("lease_epoch") == 1
        and span.attributes.get("correlation_id") == "corr-wf-1"
        and span.attributes.get("outcome") == "processed"
        for span in consume_spans
    )

    # The state remains driven by the next external M2 event, not by an invented agent result.
    _advance_functional_await_approval(harness, scope_id, key="func-after-step")
    progressed = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert progressed.state == "AWAITING_SPEC_APPROVAL"
    assert harness.runtime.step_service.reconcile_blocked_workflows(now=clock.now()) == []


def test_runtime_maintenance_runner_runs_at_startup_periodically_and_stops_cleanly(
    db_engine: Engine, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    class _SuccessExecutor:
        def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
            return StepExecutionResult(outcome=StepExecutorOutcome.SUCCEEDED, executor_ref="maint-ok")

    config = MaintenanceConfig(
        cycle_interval_seconds=0.05,
        recovery_interval_seconds=0.1,
        reconciliation_interval_seconds=0.1,
        max_messages_per_cycle=10,
        max_steps_per_cycle=10,
    )
    caplog.set_level(logging.INFO, logger="specflow.event_delivery")
    harness = _make_harness(
        db_engine,
        tmp_path,
        executor=_SuccessExecutor(),
        maintenance_config=config,
        auto_start_maintenance=True,
    )
    try:
        assert harness.runtime.maintenance_runner.is_running is True
        _seed_workflow_outbox(
            db_engine,
            harness.clock.now(),
            repository_id=101,
            issue_number=30,
            idempotency_key="wf-maintenance",
            correlation_id="corr-maint",
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            if (
                _count(db_engine, workflow_runs_table) == 1
                and _scalar(db_engine, select(workflow_steps.c.state)) == "SUCCEEDED"
                and harness.metrics.snapshot()["counters"].get("maintenance_cycles_total", 0) >= 2
            ):
                break
            time.sleep(0.02)
        assert _count(db_engine, workflow_runs_table) == 1
        assert _scalar(db_engine, select(inbox_messages.c.status)) == "PROCESSED"
        assert _scalar(db_engine, select(workflow_steps.c.state)) == "SUCCEEDED"
        metrics_snapshot = harness.metrics.snapshot()
        assert metrics_snapshot["counters"]["maintenance_runner_started_total"] == 1
        assert metrics_snapshot["counters"].get("maintenance_cycles_total", 0) >= 2
    finally:
        harness.runtime.stop_maintenance()
    assert harness.runtime.maintenance_runner.is_running is False
    assert harness.metrics.snapshot()["counters"]["maintenance_runner_stopped_total"] == 1
    assert "maintenance_runner_started" in caplog.text
    assert "maintenance_cycle_completed" in caplog.text


def test_concurrent_step_recovery_and_finalization_are_serialized_without_deadlock(
    db_engine: Engine, tmp_path: Path
) -> None:
    class _SuccessExecutor:
        def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
            return StepExecutionResult(outcome=StepExecutorOutcome.SUCCEEDED, executor_ref="old-ok")

    for index in range(3):
        clock = MutableClock()
        harness = _make_harness(db_engine, tmp_path, clock=clock, executor=_SuccessExecutor())
        workflow_id = _create_workflow(
            harness,
            issue_number=40 + index,
            idempotency_key=f"wf-race-{index}",
            correlation_id=f"corr-race-{index}",
        )
        view = harness.runtime.orchestrator.get_workflow(workflow_id)
        step_id = view.steps[0].id
        inbox_factory = lambda connection: SqlAlchemyInboxParticipant(connection)  # noqa: E731
        uow_factory = SqlAlchemyWorkflowUnitOfWorkFactory(db_engine, inbox_factory)
        claim_time = clock.now()
        uow = uow_factory.create()
        uow.begin()
        try:
            claim = uow.find_claimable_step(claim_time)
            assert claim is not None
            run = uow.get_workflow(WorkflowRunId(claim[0]).value, for_update=True)
            assert run is not None
            assert uow.lock_step(step_id, skip_locked=True)
            step = run.claim_step(WorkflowStepId(step_id), "old-worker", claim_time, 1)
            original_epoch = step.lease_epoch
            uow.save_workflow(run, created=False)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        clock.advance(5)
        final_service = WorkflowStepService(
            uow_factory=uow_factory,
            executor=_SuccessExecutor(),
            clock=clock,
            id_generator=Uuid4Generator(),
            logger=harness.runtime.logger,
            metrics=harness.metrics,
            config=WorkflowStepServiceConfig(lease_ttl_seconds=10),
            worker_id="old-worker",
        )
        barrier = threading.Barrier(2)
        errors: list[BaseException] = []

        def _recover(
            barrier: threading.Barrier = barrier,
            harness: Harness = harness,
            clock: MutableClock = clock,
            errors: list[BaseException] = errors,
        ) -> None:
            try:
                barrier.wait(timeout=5)
                harness.runtime.step_service.recover_expired_steps(now=clock.now())
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        def _finalize(
            barrier: threading.Barrier = barrier,
            final_service: WorkflowStepService = final_service,
            workflow_id: UUID = workflow_id,
            step_id: UUID = step_id,
            original_epoch: int = original_epoch,
            errors: list[BaseException] = errors,
        ) -> None:
            try:
                barrier.wait(timeout=5)
                final_service._record_result(  # noqa: SLF001
                    workflow_id,
                    step_id,
                    original_epoch,
                    StepExecutionResult(outcome=StepExecutorOutcome.SUCCEEDED, executor_ref="old-ok"),
                )
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        recovery_thread = threading.Thread(target=_recover)
        final_thread = threading.Thread(target=_finalize)
        recovery_thread.start()
        final_thread.start()
        recovery_thread.join(timeout=15)
        final_thread.join(timeout=15)
        assert not recovery_thread.is_alive()
        assert not final_thread.is_alive()
        assert errors == []
        final_view = harness.runtime.orchestrator.get_workflow(workflow_id)
        assert final_view.state == "ANALYZING"
        final_step = final_view.steps[0]
        assert final_step.state in {"PENDING", "SUCCEEDED"}
        if final_step.state == "PENDING":
            assert final_step.attempt == 2
            assert final_step.last_error_code == "LEASE_EXPIRED"
        else:
            assert final_step.attempt == 1


def test_relay_backoff_max_attempts_dead_letter_transfer_and_permanent_error(db_engine: Engine) -> None:
    now = START
    event_id = _seed_workflow_outbox(
        db_engine,
        now,
        repository_id=101,
        issue_number=60,
        idempotency_key="wf-relay-backoff",
        correlation_id="corr-relay-backoff",
    )
    factory = SqlAlchemyRelayUnitOfWorkFactory(db_engine, [m1_source_factory, m2_source_factory])
    uow = factory.create()
    uow.begin()
    envelope = uow.sources[0].claim_one_unpublished(now, max_attempts=3)
    assert envelope is not None and envelope.event_id == event_id
    uow.rollback()

    outcome1 = _record_relay_failure(factory, "github_integration", event_id, now, 3)
    assert outcome1.attempts == 1 and outcome1.exhausted is False
    assert outcome1.error_code == "RELAY_FAILURE"
    assert outcome1.next_attempt_at > now

    uow = factory.create()
    uow.begin()
    assert uow.sources[0].claim_one_unpublished(now, max_attempts=3) is None
    assert uow.relay_attempt_is_due("github_integration", event_id, now, 3) is False
    uow.rollback()

    due_at = outcome1.next_attempt_at
    uow = factory.create()
    uow.begin()
    claimed_again = uow.sources[0].claim_one_unpublished(due_at, max_attempts=3)
    assert claimed_again is not None and claimed_again.event_id == event_id
    assert uow.relay_attempt_is_due("github_integration", event_id, due_at, 3) is True
    uow.rollback()

    outcome2 = _record_relay_failure(factory, "github_integration", event_id, due_at, 3)
    assert outcome2.attempts == 2 and outcome2.exhausted is False
    outcome3 = _record_relay_failure(factory, "github_integration", event_id, outcome2.next_attempt_at, 3)
    assert outcome3.attempts == 3 and outcome3.exhausted is True
    assert outcome3.error_code == "RELAY_RETRIES_EXHAUSTED"

    uow = factory.create()
    uow.begin()
    assert uow.sources[0].claim_one_unpublished(now + timedelta(hours=1), max_attempts=3) is None
    assert uow.relay_attempt_is_due("github_integration", event_id, now + timedelta(hours=1), 3) is False
    uow.rollback()

    uow = factory.create()
    uow.begin()
    try:
        transferred = uow.dead_letter_relay_event(
            envelope,
            [Subscription("workflow", 5)],
            outcome3.error_code,
            "relay exhausted",
            outcome3.attempts,
            due_at,
        )
        source = next(s for s in uow.sources if s.source_module == "github_integration")
        source.mark_published(event_id, due_at)
        uow.commit()
    except Exception:
        uow.rollback()
        raise
    assert transferred == 1
    assert _count(db_engine, inbox_messages) == 1
    assert _scalar(db_engine, select(inbox_messages.c.status)) == "DEAD_LETTERED"
    assert _count(db_engine, dead_letters) == 1
    assert _scalar(db_engine, select(dead_letters.c.failure_code)) == "RELAY_RETRIES_EXHAUSTED"
    assert _scalar(db_engine, select(M1_OUTBOX.c.published_at).where(M1_OUTBOX.c.id == event_id)) is not None

    event2 = _seed_workflow_outbox(
        db_engine,
        due_at,
        repository_id=101,
        issue_number=61,
        idempotency_key="wf-relay-permanent",
        correlation_id="corr-relay-permanent",
    )
    outcome_perm = _record_relay_failure(factory, "github_integration", event2, due_at, 5, permanent=True)
    assert outcome_perm.attempts == 1 and outcome_perm.exhausted is True
    assert outcome_perm.error_code == "RELAY_PERMANENT_ERROR"


def _record_relay_failure(
    factory: SqlAlchemyRelayUnitOfWorkFactory,
    source_module: str,
    event_id: UUID,
    now: datetime,
    max_attempts: int,
    *,
    permanent: bool = False,
) -> Any:
    uow = factory.create()
    uow.begin()
    try:
        outcome = uow.record_relay_failure(source_module, event_id, now, max_attempts, permanent=permanent)
        uow.commit()
        return outcome
    except Exception:
        uow.rollback()
        raise


def test_m2_event_with_explicit_scope_id_skips_sdd_lookup_and_uses_scope_id_correlation(
    db_engine: Engine, tmp_path: Path
) -> None:
    class _ForbiddenLookupSddPort:
        def __init__(self, inner: SpecificationEngineSddPort) -> None:
            self.inner = inner
            self.get_calls: list[UUID] = []
            self.create_calls = 0

        def create_scope(self, **kwargs: Any) -> UUID:
            self.create_calls += 1
            return self.inner.create_scope(**kwargs)

        def get_artifact_scope(self, artifact_id: UUID) -> tuple[UUID, str] | None:
            self.get_calls.append(artifact_id)
            raise AssertionError("GetArtifact must not be called when scope_id is explicit")

    clock = MutableClock()
    gateway = InMemoryApprovalGateway()
    spec = SpecificationEngine(
        uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(db_engine),
        content_store=FileSystemContentStore(tmp_path / "content"),
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=gateway,
        semantic_analysis=None,
        clock=clock,
        id_generator=Uuid4Generator(),
    )
    spec.seed_builtin_configuration()
    sdd_port = _ForbiddenLookupSddPort(SpecificationEngineSddPort(spec))
    runtime = build_workflow_runtime(
        engine=db_engine,
        specification_engine=spec,
        sdd_port=sdd_port,
        clock=clock,
        id_generator=Uuid4Generator(),
        worker_id="worker-scope-direct",
        auto_start_maintenance=False,
    )
    harness = Harness(db_engine, spec, gateway, clock, runtime, runtime.metrics)
    workflow_id = _create_workflow(harness)
    scope_id = runtime.orchestrator.get_workflow(workflow_id).scope_id

    # Real M2 event carrying scope_id: envelope correlation uses scope_id, payload unchanged.
    prd = _propose(harness, scope_id, ArtifactType.PRD, prd_content(), "prd-corr", caller_role="product_agent")
    relay_stats = runtime.relay.run_once(max_events_per_source=10)
    assert relay_stats.published == 1
    with db_engine.connect() as connection:
        inbox_row = connection.execute(
            select(
                inbox_messages.c.event_type,
                inbox_messages.c.correlation_id,
                inbox_messages.c.payload,
            ).where(inbox_messages.c.event_type == "ArtifactVersionCreated")
        ).one()
    assert inbox_row.correlation_id == str(scope_id)
    assert inbox_row.payload["scope_id"] == str(scope_id)
    assert runtime.inbox_worker.run_once() is True

    artifact_id = prd.artifact_id
    _insert_synthetic_inbox(
        db_engine,
        source_module="specification",
        event_type="ArtifactValidated",
        payload={
            "scope_id": str(scope_id),
            "artifact_type": "FUNCTIONAL_SPECIFICATION",
            "artifact_ref": {
                "artifact_id": str(artifact_id),
                "version": 1,
                "content_hash": "sha256:" + "d" * 64,
                "schema_version": 1,
            },
            "version_id": str(uuid4()),
        },
        now=clock.now(),
    )
    assert runtime.inbox_worker.run_once() is True
    view = runtime.orchestrator.get_workflow(workflow_id)
    assert view.state == "AWAITING_SPEC_APPROVAL"
    assert sdd_port.get_calls == []
    assert _count(db_engine, artifact_scope_index) == 1


def test_retry_after_precreated_scope_is_safe_and_idempotent(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    scope_id = _scope_id_for(101, 13)
    sdd = SpecificationEngineSddPort(harness.spec)
    created_scope = sdd.create_scope(
        scope_id=scope_id,
        project_key="github:101",
        change_key="issue:13",
        profile_key="minimal",
        profile_version=1,
        idempotency_key="precreated-orphan-scope",
    )
    assert created_scope == scope_id
    assert _scalar(db_engine, select(func.count()).select_from(text("specification.scopes"))) == 1
    workflow_id = _create_workflow(
        harness,
        issue_number=13,
        idempotency_key="wf-orphan-scope",
        correlation_id="corr-orphan-scope",
    )
    view = harness.runtime.orchestrator.get_workflow(workflow_id)
    assert view.scope_id == scope_id
    assert view.state == "ANALYZING"
    assert _scalar(db_engine, select(func.count()).select_from(text("specification.scopes"))) == 1


def test_real_relay_backoff_then_dead_letter_transfer_on_simulated_db_failure(db_engine: Engine) -> None:
    from specflow.event_delivery.adapters.observability import JsonDeliveryLogger

    clock = MutableClock()
    seed_event = _seed_workflow_outbox(
        db_engine,
        clock.now(),
        repository_id=101,
        issue_number=70,
        idempotency_key="wf-relay-real-failure",
        correlation_id="corr-relay-real-failure",
    )
    with db_engine.begin() as connection:
        connection.execute(
            text(
                """
                CREATE OR REPLACE FUNCTION eventing.test_fail_pending_inbox()
                RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.status = 'PENDING' AND NEW.consumer_name = 'workflow' THEN
                        RAISE EXCEPTION 'simulated relay insertion failure';
                    END IF;
                    RETURN NEW;
                END;
                $$
                """
            )
        )
        connection.execute(
            text(
                """
                CREATE TRIGGER test_fail_pending_inbox_trigger
                BEFORE INSERT ON eventing.inbox_messages
                FOR EACH ROW EXECUTE FUNCTION eventing.test_fail_pending_inbox()
                """
            )
        )
    registry = StaticSubscriptionRegistry()
    registry.register("github_integration", "WorkflowRequested", Subscription("workflow", 5))
    relay = OutboxRelay(
        uow_factory=SqlAlchemyRelayUnitOfWorkFactory(db_engine, [m1_source_factory, m2_source_factory]),
        subscriptions=registry,
        clock=clock,
        logger=JsonDeliveryLogger("specflow.test.relay"),
        metrics=InMemoryMetricsCollector(),
        relay_retry_policy=RetryPolicy(max_attempts=2),
    )
    try:
        first = relay.run_once(max_events_per_source=10)
        assert first.failures == 1
        assert first.dead_lettered == 0
        assert first.published == 0
        assert _count(db_engine, dead_letters) == 0
        assert _scalar(db_engine, select(relay_attempts.c.attempts).where(relay_attempts.c.event_id == seed_event)) == 1
        next_at = _scalar(
            db_engine, select(relay_attempts.c.next_attempt_at).where(relay_attempts.c.event_id == seed_event)
        )
        assert isinstance(next_at, datetime) and next_at > clock.now()
        skipped = relay.run_once(max_events_per_source=10)
        assert skipped.published == 0 and skipped.failures == 0
        assert _count(db_engine, dead_letters) == 0

        clock.advance((next_at - clock.now()).total_seconds() + 1)
        second = relay.run_once(max_events_per_source=10)
        assert second.failures == 1
        assert second.dead_lettered == 1
        assert second.published == 0
        assert _scalar(db_engine, select(relay_attempts.c.attempts).where(relay_attempts.c.event_id == seed_event)) == 2
        assert _scalar(db_engine, select(relay_attempts.c.last_error_code)) == "RELAY_RETRIES_EXHAUSTED"
        assert _scalar(db_engine, select(M1_OUTBOX.c.published_at).where(M1_OUTBOX.c.id == seed_event)) is not None
        assert _scalar(db_engine, select(inbox_messages.c.status)) == "DEAD_LETTERED"
        assert _scalar(db_engine, select(dead_letters.c.failure_code)) == "RELAY_RETRIES_EXHAUSTED"
        assert _scalar(db_engine, select(dead_letters.c.attempts)) == 2
        assert _scalar(db_engine, select(dead_letters.c.source_event_id)) == seed_event
        third = relay.run_once(max_events_per_source=10)
        assert third.published == 0 and third.failures == 0 and third.dead_lettered == 0
    finally:
        with db_engine.begin() as connection:
            connection.execute(
                text("DROP TRIGGER IF EXISTS test_fail_pending_inbox_trigger ON eventing.inbox_messages")
            )
            connection.execute(text("DROP FUNCTION IF EXISTS eventing.test_fail_pending_inbox()"))
