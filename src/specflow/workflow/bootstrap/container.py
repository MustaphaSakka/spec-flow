from __future__ import annotations

import random
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine

from ...event_delivery.adapters.observability import InMemoryMetricsCollector, JsonDeliveryLogger
from ...event_delivery.adapters.outbox_sources import (
    m1_source_factory,
    m1_stats_provider,
    m2_source_factory,
    m2_stats_provider,
)
from ...event_delivery.adapters.persistence.inbox_store import (
    SqlAlchemyInboxParticipant,
    SqlAlchemyInboxWorkerStore,
)
from ...event_delivery.adapters.persistence.maintenance_store import (
    SqlAlchemyEventDeliveryMaintenanceStore,
)
from ...event_delivery.adapters.persistence.relay_uow import SqlAlchemyRelayUnitOfWorkFactory
from ...event_delivery.adapters.subscriptions import StaticSubscriptionRegistry
from ...event_delivery.application.contracts import RetryPolicy, Subscription
from ...event_delivery.application.inbox_worker import InboxWorker
from ...event_delivery.application.maintenance import EventDeliveryMaintenanceService
from ...event_delivery.application.relay import OutboxRelay
from ...shared.clock import Clock, SystemClock
from ...shared.ids import IdGenerator, Uuid4Generator
from ...specification.adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from ...specification.adapters.outbound.content.filesystem_store import FileSystemContentStore
from ...specification.adapters.outbound.persistence.uow import SqlAlchemySpecificationUnitOfWorkFactory
from ...specification.adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from ...specification.application.engine import SpecificationEngine
from ..adapters.persistence.uow import SqlAlchemyWorkflowUnitOfWorkFactory
from ..adapters.sdd_client import SpecificationEngineSddPort
from ..application.orchestrator import (
    SUPPORTED_EVENTS,
    DefaultGatePolicy,
    WorkflowConfig,
    WorkflowOrchestratorService,
)
from ..application.ports import GatePolicy, SddPort, StepExecutorPort
from ..application.step_service import WorkflowStepService, WorkflowStepServiceConfig
from .config import WorkflowSettings

WORKFLOW_CONSUMER_NAME = "workflow"


@dataclass(frozen=True)
class WorkflowRuntime:
    orchestrator: WorkflowOrchestratorService
    step_service: WorkflowStepService
    relay: OutboxRelay
    inbox_worker: InboxWorker
    maintenance: EventDeliveryMaintenanceService
    subscriptions: StaticSubscriptionRegistry
    logger: JsonDeliveryLogger
    metrics: InMemoryMetricsCollector


def build_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def build_specification_engine_for_runtime(
    settings: WorkflowSettings,
    *,
    engine: Engine,
    content_store_path: Path | None = None,
) -> SpecificationEngine:
    path = content_store_path if content_store_path is not None else settings.content_store_path
    return SpecificationEngine(
        uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(engine),
        content_store=FileSystemContentStore(path),
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=InMemoryApprovalGateway(),
        semantic_analysis=None,
        clock=SystemClock(),
        id_generator=Uuid4Generator(),
    )


def build_workflow_runtime(
    *,
    engine: Engine,
    specification_engine: SpecificationEngine,
    workflow_config: WorkflowConfig | None = None,
    step_config: WorkflowStepServiceConfig | None = None,
    executor: StepExecutorPort | None = None,
    gate_policy: GatePolicy | None = None,
    sdd_port: SddPort | None = None,
    clock: Clock | None = None,
    id_generator: IdGenerator | None = None,
    worker_id: str = "workflow-worker-1",
    inbox_max_attempts: int = 5,
    inbox_lease_ttl_seconds: int = 30,
    inbox_heartbeat_interval_seconds: float = 10.0,
    delivery_logger: JsonDeliveryLogger | None = None,
    metrics: InMemoryMetricsCollector | None = None,
    relay_rng: random.Random | None = None,
    worker_rng: random.Random | None = None,
    maintenance_rng: random.Random | None = None,
    inbox_retry_policy: RetryPolicy | None = None,
) -> WorkflowRuntime:
    runtime_clock = clock if clock is not None else SystemClock()
    runtime_ids = id_generator if id_generator is not None else Uuid4Generator()
    logger = delivery_logger if delivery_logger is not None else JsonDeliveryLogger()
    collector = metrics if metrics is not None else InMemoryMetricsCollector()

    def inbox_factory(connection: Connection) -> SqlAlchemyInboxParticipant:
        return SqlAlchemyInboxParticipant(connection)

    workflow_uow_factory = SqlAlchemyWorkflowUnitOfWorkFactory(engine, inbox_factory)
    effective_sdd_port = sdd_port if sdd_port is not None else SpecificationEngineSddPort(specification_engine)
    orchestrator = WorkflowOrchestratorService(
        uow_factory=workflow_uow_factory,
        sdd=effective_sdd_port,
        clock=runtime_clock,
        id_generator=runtime_ids,
        logger=logger,
        metrics=collector,
        config=workflow_config or WorkflowConfig(),
        gate_policy=gate_policy or DefaultGatePolicy(),
    )
    step_service = WorkflowStepService(
        uow_factory=workflow_uow_factory,
        executor=executor,
        clock=runtime_clock,
        id_generator=runtime_ids,
        logger=logger,
        metrics=collector,
        config=step_config or WorkflowStepServiceConfig(),
        worker_id=worker_id,
    )

    subscriptions = StaticSubscriptionRegistry()
    workflow_subscription = Subscription(consumer_name=WORKFLOW_CONSUMER_NAME, max_attempts=inbox_max_attempts)
    for source_module, event_type in SUPPORTED_EVENTS:
        subscriptions.register(source_module, event_type, workflow_subscription)

    relay = OutboxRelay(
        uow_factory=SqlAlchemyRelayUnitOfWorkFactory(engine, [m1_source_factory, m2_source_factory]),
        subscriptions=subscriptions,
        clock=runtime_clock,
        logger=logger,
        metrics=collector,
        rng=relay_rng,
    )
    inbox_worker = InboxWorker(
        store=SqlAlchemyInboxWorkerStore(engine),
        handler=orchestrator,
        consumer_name=WORKFLOW_CONSUMER_NAME,
        worker_id=worker_id,
        clock=runtime_clock,
        logger=logger,
        metrics=collector,
        lease_ttl_seconds=inbox_lease_ttl_seconds,
        heartbeat_interval_seconds=inbox_heartbeat_interval_seconds,
        retry_policy=inbox_retry_policy,
        rng=worker_rng,
    )
    maintenance = EventDeliveryMaintenanceService(
        store=SqlAlchemyEventDeliveryMaintenanceStore(engine),
        outbox_stats=(m1_stats_provider(engine), m2_stats_provider(engine)),
        logger=logger,
        metrics=collector,
        retry_policy=inbox_retry_policy,
        rng=maintenance_rng,
    )
    return WorkflowRuntime(
        orchestrator=orchestrator,
        step_service=step_service,
        relay=relay,
        inbox_worker=inbox_worker,
        maintenance=maintenance,
        subscriptions=subscriptions,
        logger=logger,
        metrics=collector,
    )


def build_runtime_from_settings(settings: WorkflowSettings) -> WorkflowRuntime:
    engine = build_engine(settings.database_url)
    specification_engine = build_specification_engine_for_runtime(settings, engine=engine)
    return build_workflow_runtime(
        engine=engine,
        specification_engine=specification_engine,
        workflow_config=WorkflowConfig(
            profile_key=settings.profile_key,
            profile_version=settings.profile_version,
            max_attempts_per_step=settings.max_attempts_per_step,
        ),
        step_config=WorkflowStepServiceConfig(lease_ttl_seconds=settings.step_lease_ttl_seconds),
        inbox_max_attempts=settings.inbox_max_attempts,
        inbox_lease_ttl_seconds=settings.inbox_lease_ttl_seconds,
    )
