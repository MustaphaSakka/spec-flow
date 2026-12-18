from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Connection, Engine, create_engine

from ...event_delivery.adapters.observability import (
    InMemoryMetricsCollector,
    JsonDeliveryLogger,
    OpenTelemetryTracer,
)
from ...event_delivery.adapters.outbox_sources import (
    m1_source_factory,
    m1_stats_provider,
    m2_source_factory,
    m2_stats_provider,
    m3_approval_source_factory,
    m3_approval_stats_provider,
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
from ...event_delivery.application.contracts import MessageHandler, RetryPolicy, Subscription
from ...event_delivery.application.inbox_worker import InboxWorker
from ...event_delivery.application.maintenance import EventDeliveryMaintenanceService
from ...event_delivery.application.relay import OutboxRelay
from ...shared.clock import Clock, SystemClock
from ...shared.ids import IdGenerator, Uuid4Generator
from ...shared.tracing import TechnicalTracer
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
from ..application.ports import ApprovalPort, GatePolicy, SddPort, StepExecutorPort
from ..application.step_service import WorkflowStepService, WorkflowStepServiceConfig
from .config import WorkflowSettings
from .maintenance import MaintenanceConfig, MaintenanceRunner

WORKFLOW_CONSUMER_NAME = "workflow"


@dataclass(frozen=True)
class WorkflowRuntime:
    orchestrator: WorkflowOrchestratorService
    step_service: WorkflowStepService
    relay: OutboxRelay
    inbox_worker: InboxWorker
    maintenance: EventDeliveryMaintenanceService
    maintenance_runner: MaintenanceRunner
    subscriptions: StaticSubscriptionRegistry
    logger: JsonDeliveryLogger
    metrics: InMemoryMetricsCollector
    tracer: TechnicalTracer
    approval_bridge_worker: InboxWorker | None = None

    def start_maintenance(self) -> None:
        self.maintenance_runner.start()

    def stop_maintenance(self, *, timeout_seconds: float = 5.0) -> None:
        self.maintenance_runner.stop(timeout_seconds=timeout_seconds)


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
    tracer: TechnicalTracer | None = None,
    maintenance_config: MaintenanceConfig | None = None,
    auto_start_maintenance: bool = True,
    maintenance_monotonic: Callable[[], float] | None = None,
    simulated_approvals: Callable[[], int] | None = None,
    approval_port: ApprovalPort | None = None,
    approval_bridge_handler: MessageHandler | None = None,
    approval_bridge_consumer_name: str = "specification.approval_bridge",
    approval_outbox_enabled: bool = False,
) -> WorkflowRuntime:
    runtime_clock = clock if clock is not None else SystemClock()
    runtime_ids = id_generator if id_generator is not None else Uuid4Generator()
    logger = delivery_logger if delivery_logger is not None else JsonDeliveryLogger()
    collector = metrics if metrics is not None else InMemoryMetricsCollector()
    runtime_tracer = tracer if tracer is not None else OpenTelemetryTracer()

    def inbox_factory(connection: Connection) -> SqlAlchemyInboxParticipant:
        return SqlAlchemyInboxParticipant(connection)

    workflow_uow_factory = SqlAlchemyWorkflowUnitOfWorkFactory(engine, inbox_factory)
    effective_sdd_port: SddPort = sdd_port if sdd_port is not None else SpecificationEngineSddPort(specification_engine)
    effective_workflow_config = workflow_config or WorkflowConfig()
    orchestrator = WorkflowOrchestratorService(
        uow_factory=workflow_uow_factory,
        sdd=effective_sdd_port,
        clock=runtime_clock,
        id_generator=runtime_ids,
        logger=logger,
        metrics=collector,
        config=effective_workflow_config,
        gate_policy=gate_policy or DefaultGatePolicy(),
        approval_port=approval_port,
        tracer=runtime_tracer,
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
        tracer=runtime_tracer,
        sdd=effective_sdd_port,
        workflow_config=effective_workflow_config,
        approval_port=approval_port,
    )

    subscriptions = StaticSubscriptionRegistry()
    workflow_subscription = Subscription(consumer_name=WORKFLOW_CONSUMER_NAME, max_attempts=inbox_max_attempts)
    for source_module, event_type in SUPPORTED_EVENTS:
        subscriptions.register(source_module, event_type, workflow_subscription)
    if approval_bridge_handler is not None:
        bridge_subscription = Subscription(
            consumer_name=approval_bridge_consumer_name,
            max_attempts=inbox_max_attempts,
        )
        for event_type in ("ApprovalGranted", "ApprovalRejected"):
            subscriptions.register("human_approval", event_type, bridge_subscription)
    source_factories = [m1_source_factory, m2_source_factory]
    outbox_stats: tuple[object, ...] = (m1_stats_provider(engine), m2_stats_provider(engine))
    if approval_outbox_enabled:
        source_factories.append(m3_approval_source_factory)
        outbox_stats = (*outbox_stats, m3_approval_stats_provider(engine))

    relay = OutboxRelay(
        uow_factory=SqlAlchemyRelayUnitOfWorkFactory(engine, source_factories),
        subscriptions=subscriptions,
        clock=runtime_clock,
        logger=logger,
        metrics=collector,
        rng=relay_rng,
        tracer=runtime_tracer,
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
        tracer=runtime_tracer,
    )
    bridge_worker: InboxWorker | None = None
    if approval_bridge_handler is not None:
        bridge_worker = InboxWorker(
            store=SqlAlchemyInboxWorkerStore(engine),
            handler=approval_bridge_handler,
            consumer_name=approval_bridge_consumer_name,
            worker_id=f"{worker_id}:approval-bridge",
            clock=runtime_clock,
            logger=logger,
            metrics=collector,
            lease_ttl_seconds=inbox_lease_ttl_seconds,
            heartbeat_interval_seconds=inbox_heartbeat_interval_seconds,
            retry_policy=inbox_retry_policy,
            rng=worker_rng,
            tracer=runtime_tracer,
        )
    maintenance = EventDeliveryMaintenanceService(
        store=SqlAlchemyEventDeliveryMaintenanceStore(engine),
        outbox_stats=outbox_stats,  # type: ignore[arg-type]
        logger=logger,
        metrics=collector,
        retry_policy=inbox_retry_policy,
        rng=maintenance_rng,
    )
    maintenance_runner = MaintenanceRunner(
        relay=relay,
        inbox_worker=inbox_worker,
        step_service=step_service,
        maintenance=maintenance,
        clock=runtime_clock,
        logger=logger,
        metrics=collector,
        config=maintenance_config,
        monotonic=maintenance_monotonic if maintenance_monotonic is not None else time.monotonic,
        simulated_approvals=simulated_approvals,
        extra_inbox_workers=(bridge_worker,) if bridge_worker is not None else (),
    )
    runtime = WorkflowRuntime(
        orchestrator=orchestrator,
        step_service=step_service,
        relay=relay,
        inbox_worker=inbox_worker,
        maintenance=maintenance,
        maintenance_runner=maintenance_runner,
        subscriptions=subscriptions,
        logger=logger,
        metrics=collector,
        tracer=runtime_tracer,
        approval_bridge_worker=bridge_worker,
    )
    if auto_start_maintenance:
        maintenance_runner.start()
    return runtime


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
        maintenance_config=MaintenanceConfig(
            cycle_interval_seconds=settings.maintenance_cycle_interval_seconds,
            recovery_interval_seconds=settings.maintenance_recovery_interval_seconds,
            reconciliation_interval_seconds=settings.maintenance_reconciliation_interval_seconds,
            max_messages_per_cycle=settings.maintenance_max_messages_per_cycle,
            max_steps_per_cycle=settings.maintenance_max_steps_per_cycle,
        ),
        auto_start_maintenance=settings.maintenance_auto_start,
    )
