from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, insert

from ..agent_execution.adapters.simulated import (
    SimulatedAgentBehavior,
    default_simulated_agents,
)
from ..agent_execution.application.llm_contracts import LlmGenerationConfig
from ..agent_execution.application.ports import LlmGateway
from ..agent_execution.application.prompts import PromptRegistry
from ..agent_execution.application.runtime import AgentRuntime
from ..bootstrap.approval_bridge import ApprovalBridgeHandler
from ..bootstrap.human_approval import (
    HumanApprovalGatewayAdapter,
    SpecificationArtifactStatusAdapter,
    WorkflowApprovalPortAdapter,
    build_human_approval_service,
)
from ..event_delivery.adapters.observability import (
    InMemoryMetricsCollector,
    JsonDeliveryLogger,
    OpenTelemetryTracer,
)
from ..event_delivery.adapters.persistence.inbox_store import SqlAlchemyInboxParticipant
from ..github_integration.adapters.outbound.persistence.tables import (
    outbox_events as github_outbox_events,
)
from ..human_approval.adapters.outbound.identity.local_config import LocalIdentityProvider
from ..human_approval.application.ports import IdentityProviderPort
from ..human_approval.application.service import HumanApprovalService
from ..shared.clock import Clock, SystemClock
from ..shared.ids import IdGenerator, Uuid4Generator
from ..shared.tracing import TechnicalTracer
from ..specification.adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from ..specification.adapters.outbound.content.filesystem_store import FileSystemContentStore
from ..specification.adapters.outbound.persistence.uow import SqlAlchemySpecificationUnitOfWorkFactory
from ..specification.adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from ..specification.application.engine import SpecificationEngine
from ..workflow.adapters.agent_step_executor import SimulatedAgentStepExecutor
from ..workflow.adapters.persistence.uow import SqlAlchemyWorkflowUnitOfWorkFactory
from ..workflow.adapters.sdd_client import SpecificationEngineSddPort
from ..workflow.application.orchestrator import WorkflowConfig
from ..workflow.application.ports import StepExecutorPort
from ..workflow.application.step_service import WorkflowStepServiceConfig
from ..workflow.application.views import WorkflowRunView
from ..workflow.bootstrap.container import WorkflowRuntime, build_workflow_runtime
from ..workflow.bootstrap.maintenance import MaintenanceConfig, MaintenanceCycleStats
from ..workflow.bootstrap.simulated_approvals import (
    SimulatedApprovalConfig,
    SimulatedApprovalProcessor,
)
from .llm import (
    LlmSettings,
    build_hybrid_agent_roster,
    build_llm_gateway,
    llm_generation_config,
)
from .mvp4 import Mvp4Components, Mvp4Config, build_mvp4_components
from .mvp5 import Mvp5Components, Mvp5Config, build_mvp5_components


@dataclass(frozen=True, slots=True)
class MvpScenarioConfig:
    profile_key: str = "mvp"
    profile_version: int = 1
    max_attempts_per_step: int = 3
    max_correction_iterations: int = 3
    pr_gate_enabled: bool = True
    simulated_approvals_enabled: bool = False
    agent_mode: Literal["simulated", "cognitive"] = "simulated"
    mvp4: Mvp4Config | None = None
    mvp5: Mvp5Config | None = None
    testing_failures: int = 0
    review_changes_requested: int = 0
    product_validation_failures: int = 0
    spec_rejections: int = 0
    plan_rejections: int = 0
    pr_rejections: int = 0
    worker_id: str = "mvp-worker-1"
    step_lease_ttl_seconds: int = 30
    inbox_max_attempts: int = 5
    maintenance_config: MaintenanceConfig = field(default_factory=MaintenanceConfig)

    def __post_init__(self) -> None:
        if self.max_attempts_per_step <= 0:
            raise ValueError("max_attempts_per_step must be positive")
        if self.max_correction_iterations <= 0:
            raise ValueError("max_correction_iterations must be positive")
        if self.step_lease_ttl_seconds <= 0:
            raise ValueError("step_lease_ttl_seconds must be positive")
        if self.inbox_max_attempts <= 0:
            raise ValueError("inbox_max_attempts must be positive")
        if self.agent_mode not in ("simulated", "cognitive"):
            raise ValueError("agent_mode must be 'simulated' or 'cognitive'")
        if self.mvp4 is not None and self.agent_mode != "cognitive":
            raise ValueError("mvp4 execution requires agent_mode='cognitive'")
        if self.mvp5 is not None:
            if self.agent_mode != "cognitive" or self.mvp4 is None:
                raise ValueError("mvp5 requires agent_mode='cognitive' and mvp4 execution config")
            if self.simulated_approvals_enabled:
                raise ValueError("mvp5 requires persisted human approvals (simulated_approvals_enabled=False)")


@dataclass(frozen=True)
class MvpRuntime:
    runtime: WorkflowRuntime
    approval_processor: SimulatedApprovalProcessor | None
    agent_runtime: AgentRuntime
    step_executor: StepExecutorPort
    sdd_port: SpecificationEngineSddPort
    config: MvpScenarioConfig
    human_approval: HumanApprovalService | None = None
    specification_engine: SpecificationEngine | None = None
    approval_gateway_adapter: HumanApprovalGatewayAdapter | None = None
    llm_gateway: LlmGateway | None = None
    prompt_registry: PromptRegistry | None = None
    mvp4_components: Mvp4Components | None = None
    mvp5_components: Mvp5Components | None = None


@dataclass(frozen=True)
class MvpScenarioResult:
    workflow: WorkflowRunView
    cycles: int
    mvp: MvpRuntime
    cycle_stats: tuple[MaintenanceCycleStats, ...]


def build_mvp_specification_engine(
    engine: Engine,
    *,
    content_store_path: Path,
    clock: Clock | None = None,
    approval_gateway: InMemoryApprovalGateway | None = None,
    id_generator: IdGenerator | None = None,
) -> tuple[SpecificationEngine, InMemoryApprovalGateway]:
    gateway = approval_gateway if approval_gateway is not None else InMemoryApprovalGateway()
    specification_engine = SpecificationEngine(
        uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(engine),
        content_store=FileSystemContentStore(content_store_path),
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=gateway,
        semantic_analysis=None,
        clock=clock if clock is not None else SystemClock(),
        id_generator=id_generator if id_generator is not None else Uuid4Generator(),
    )
    specification_engine.seed_builtin_configuration()
    return specification_engine, gateway


def build_mvp_runtime(
    *,
    engine: Engine,
    specification_engine: SpecificationEngine,
    approval_gateway: InMemoryApprovalGateway | None = None,
    config: MvpScenarioConfig | None = None,
    clock: Clock | None = None,
    id_generator: IdGenerator | None = None,
    logger: JsonDeliveryLogger | None = None,
    metrics: InMemoryMetricsCollector | None = None,
    tracer: TechnicalTracer | None = None,
    auto_start_maintenance: bool = False,
    executor: StepExecutorPort | None = None,
    identity_provider: IdentityProviderPort | None = None,
    human_approval_service: HumanApprovalService | None = None,
    approval_gateway_adapter: HumanApprovalGatewayAdapter | None = None,
    llm_gateway: LlmGateway | None = None,
    llm_settings: LlmSettings | None = None,
    prompt_registry: PromptRegistry | None = None,
    llm_generation: LlmGenerationConfig | None = None,
) -> MvpRuntime:
    active_config = config if config is not None else MvpScenarioConfig()
    runtime_clock = clock if clock is not None else SystemClock()
    runtime_ids = id_generator if id_generator is not None else Uuid4Generator()
    runtime_logger = logger if logger is not None else JsonDeliveryLogger()
    runtime_metrics = metrics if metrics is not None else InMemoryMetricsCollector()
    runtime_tracer = tracer if tracer is not None else OpenTelemetryTracer()

    def inbox_factory(connection: Connection) -> SqlAlchemyInboxParticipant:
        return SqlAlchemyInboxParticipant(connection)

    workflow_uow_factory = SqlAlchemyWorkflowUnitOfWorkFactory(engine, inbox_factory)
    sdd_port = SpecificationEngineSddPort(specification_engine)
    mvp4_components: Mvp4Components | None = None
    if active_config.mvp4 is not None:
        mvp4_components = build_mvp4_components(
            engine=engine,
            config=active_config.mvp4,
            clock=runtime_clock,
            id_generator=runtime_ids,
            logger=runtime_logger,
            metrics=runtime_metrics,
            tracer=runtime_tracer,
        )
    simulated_behavior = SimulatedAgentBehavior(
        testing_failures=active_config.testing_failures,
        review_changes_requested=active_config.review_changes_requested,
        product_validation_failures=active_config.product_validation_failures,
    )
    effective_gateway: LlmGateway | None = llm_gateway
    effective_prompts: PromptRegistry | None = prompt_registry
    if active_config.agent_mode == "cognitive":
        if effective_gateway is None:
            llm_settings_value = llm_settings if llm_settings is not None else LlmSettings()
            effective_gateway = build_llm_gateway(
                llm_settings_value,
                tracer=runtime_tracer,
                logger=runtime_logger,
                metrics=runtime_metrics,
            )
            if llm_generation is None:
                llm_generation = llm_generation_config(llm_settings_value)
        agents = build_hybrid_agent_roster(
            llm_gateway=effective_gateway,
            prompt_registry=effective_prompts,
            generation=llm_generation,
            simulated_behavior=simulated_behavior,
            coding_toolbox=mvp4_components.coding_toolbox if mvp4_components is not None else None,
            testing_toolbox=mvp4_components.testing_toolbox if mvp4_components is not None else None,
            coding_config=active_config.mvp4.coding if active_config.mvp4 is not None else None,
            testing_config=active_config.mvp4.testing if active_config.mvp4 is not None else None,
            include_review_pr=active_config.mvp5 is not None,
        )
    else:
        agents = default_simulated_agents(simulated_behavior)
    agent_runtime = AgentRuntime(agents, tracer=runtime_tracer)
    simulated_executor = SimulatedAgentStepExecutor(
        runtime=agent_runtime,
        sdd=sdd_port,
        workspace_port=mvp4_components.workspace_step_port if mvp4_components is not None else None,
        tracer=runtime_tracer,
    )
    base_step_executor: StepExecutorPort = executor if executor is not None else simulated_executor
    step_executor: StepExecutorPort = base_step_executor

    approval_processor: SimulatedApprovalProcessor | None = None
    approval_port: WorkflowApprovalPortAdapter | None = None
    bridge_handler: ApprovalBridgeHandler | None = None
    simulated_approvals: Callable[[], int] | None = None
    service: HumanApprovalService | None = human_approval_service
    gateway_adapter: HumanApprovalGatewayAdapter | None = approval_gateway_adapter
    approval_outbox_enabled = False

    if active_config.simulated_approvals_enabled:
        gateway = approval_gateway if approval_gateway is not None else InMemoryApprovalGateway()
        approval_processor = SimulatedApprovalProcessor(
            engine=engine,
            specification_engine=specification_engine,
            approval_gateway=gateway,
            uow_factory=workflow_uow_factory,
            clock=runtime_clock,
            logger=runtime_logger,
            metrics=runtime_metrics,
            config=SimulatedApprovalConfig(
                spec_rejections=active_config.spec_rejections,
                plan_rejections=active_config.plan_rejections,
                pr_rejections=active_config.pr_rejections,
                inbox_max_attempts=active_config.inbox_max_attempts,
            ),
        )
        processor = approval_processor

        def _run_simulated_approvals() -> int:
            return processor.process_pending_approvals().decisions

        simulated_approvals = _run_simulated_approvals
    else:
        if service is None:
            artifact_status_port = SpecificationArtifactStatusAdapter(specification_engine)
            service = build_human_approval_service(
                engine=engine,
                identity_provider=identity_provider or LocalIdentityProvider({}),
                artifact_status_port=artifact_status_port,
                clock=runtime_clock,
                id_generator=runtime_ids,
                logger=runtime_logger,
                metrics=runtime_metrics,
                tracer=runtime_tracer,
            )
        approval_port = WorkflowApprovalPortAdapter(service)
        bridge_handler = ApprovalBridgeHandler(
            engine=engine,
            specification_engine=specification_engine,
            clock=runtime_clock,
            logger=runtime_logger,
            metrics=runtime_metrics,
        )
        approval_outbox_enabled = True

    mvp5_components: Mvp5Components | None = None
    if active_config.mvp5 is not None:
        if active_config.mvp4 is None or mvp4_components is None:
            raise ValueError("mvp5 runtime requires mvp4 execution components")
        mvp5_components = build_mvp5_components(
            engine=engine,
            config=active_config.mvp5,
            mvp4_config=active_config.mvp4,
            pr_gate_enabled=active_config.pr_gate_enabled,
            mvp4_components=mvp4_components,
            runtime=agent_runtime,
            base_executor=base_step_executor,
            sdd=sdd_port,
            human_approval_service=service,
            clock=runtime_clock,
            id_generator=runtime_ids,
            logger=runtime_logger,
            metrics=runtime_metrics,
            tracer=runtime_tracer,
        )
        step_executor = mvp5_components.step_executor
    workflow_config = WorkflowConfig(
        profile_key=active_config.profile_key,
        profile_version=active_config.profile_version,
        max_attempts_per_step=active_config.max_attempts_per_step,
        max_correction_iterations=active_config.max_correction_iterations,
        pr_gate_enabled=active_config.pr_gate_enabled,
    )
    runtime = build_workflow_runtime(
        engine=engine,
        specification_engine=specification_engine,
        workflow_config=workflow_config,
        step_config=WorkflowStepServiceConfig(lease_ttl_seconds=active_config.step_lease_ttl_seconds),
        executor=step_executor,
        sdd_port=sdd_port,
        clock=runtime_clock,
        id_generator=runtime_ids,
        worker_id=active_config.worker_id,
        inbox_max_attempts=active_config.inbox_max_attempts,
        delivery_logger=runtime_logger,
        metrics=runtime_metrics,
        tracer=runtime_tracer,
        maintenance_config=active_config.maintenance_config,
        auto_start_maintenance=auto_start_maintenance,
        simulated_approvals=simulated_approvals,
        approval_port=approval_port,
        approval_bridge_handler=bridge_handler,
        approval_outbox_enabled=approval_outbox_enabled,
    )
    return MvpRuntime(
        runtime=runtime,
        approval_processor=approval_processor,
        agent_runtime=agent_runtime,
        step_executor=step_executor,
        sdd_port=sdd_port,
        config=active_config,
        human_approval=service if not active_config.simulated_approvals_enabled else None,
        specification_engine=specification_engine,
        approval_gateway_adapter=gateway_adapter,
        llm_gateway=effective_gateway if active_config.agent_mode == "cognitive" else None,
        prompt_registry=effective_prompts if active_config.agent_mode == "cognitive" else None,
        mvp4_components=mvp4_components,
        mvp5_components=mvp5_components,
    )


def build_persisted_mvp_runtime(
    *,
    engine: Engine,
    content_store_path: Path,
    identity_provider: IdentityProviderPort,
    config: MvpScenarioConfig | None = None,
    clock: Clock | None = None,
    id_generator: IdGenerator | None = None,
    logger: JsonDeliveryLogger | None = None,
    metrics: InMemoryMetricsCollector | None = None,
    tracer: TechnicalTracer | None = None,
    auto_start_maintenance: bool = False,
    executor: StepExecutorPort | None = None,
    llm_gateway: LlmGateway | None = None,
    llm_settings: LlmSettings | None = None,
    prompt_registry: PromptRegistry | None = None,
    llm_generation: LlmGenerationConfig | None = None,
) -> MvpRuntime:
    """Compose le runtime MVP-2/MVP-3 avec approbations persistées et agents simulés ou cognitifs."""
    active_config = config if config is not None else MvpScenarioConfig()
    if active_config.simulated_approvals_enabled:
        raise ValueError("persisted MVP runtime requires simulated_approvals_enabled=False")
    runtime_clock = clock if clock is not None else SystemClock()
    runtime_ids = id_generator if id_generator is not None else Uuid4Generator()
    runtime_logger = logger if logger is not None else JsonDeliveryLogger()
    runtime_metrics = metrics if metrics is not None else InMemoryMetricsCollector()
    runtime_tracer = tracer if tracer is not None else OpenTelemetryTracer()

    artifact_status_port = SpecificationArtifactStatusAdapter()
    service = build_human_approval_service(
        engine=engine,
        identity_provider=identity_provider,
        artifact_status_port=artifact_status_port,
        clock=runtime_clock,
        id_generator=runtime_ids,
        logger=runtime_logger,
        metrics=runtime_metrics,
        tracer=runtime_tracer,
    )
    gateway_adapter = HumanApprovalGatewayAdapter(service)
    specification_engine = SpecificationEngine(
        uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(engine),
        content_store=FileSystemContentStore(content_store_path),
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=gateway_adapter,
        semantic_analysis=None,
        clock=runtime_clock,
        id_generator=runtime_ids,
    )
    specification_engine.seed_builtin_configuration()
    artifact_status_port.bind(specification_engine)
    return build_mvp_runtime(
        engine=engine,
        specification_engine=specification_engine,
        approval_gateway=None,
        config=active_config,
        clock=runtime_clock,
        id_generator=runtime_ids,
        logger=runtime_logger,
        metrics=runtime_metrics,
        tracer=runtime_tracer,
        auto_start_maintenance=auto_start_maintenance,
        executor=executor,
        identity_provider=identity_provider,
        human_approval_service=service,
        approval_gateway_adapter=gateway_adapter,
        llm_gateway=llm_gateway,
        llm_settings=llm_settings,
        prompt_registry=prompt_registry,
        llm_generation=llm_generation,
    )


def seed_workflow_requested(
    engine: Engine,
    now: datetime,
    *,
    repository_id: int = 101,
    issue_number: int = 1,
    idempotency_key: str | None = None,
    correlation_id: str = "mvp-scenario",
    event_id: UUID | None = None,
    aggregate_id: UUID | None = None,
) -> UUID:
    """Seed déterministe d'un événement M1 WorkflowRequested pour le scénario automatisé."""
    eid = event_id if event_id is not None else uuid4()
    payload = {
        "eventId": str(eid),
        "eventType": "WorkflowRequested",
        "schemaVersion": "1",
        "occurredAt": now.isoformat(),
        "idempotencyKey": idempotency_key or f"github:issue:{repository_id}:{issue_number}",
        "correlationId": correlation_id,
        "intakeId": str(uuid4()),
        "source": "github",
        "deliveryId": f"mvp-scenario-{repository_id}-{issue_number}-{eid}",
        "repository": {
            "id": repository_id,
            "fullName": f"simulated/repo-{repository_id}",
            "defaultBranch": "main",
            "installationId": 1,
        },
        "issue": {
            "id": 10000 + issue_number,
            "number": issue_number,
            "title": f"MVP scenario issue #{issue_number}",
            "body": "Simulated end-to-end workflow request",
            "authorLogin": "simulated",
            "labels": ["specflow"],
            "state": "open",
            "htmlUrl": f"https://github.com/simulated/repo-{repository_id}/issues/{issue_number}",
            "createdAt": now.isoformat(),
            "updatedAt": now.isoformat(),
            "contentHash": "sha256:" + "a" * 64,
            "untrusted": True,
        },
        "activation": {"label": "specflow", "rule": "label-opt-in", "policyVersion": "1"},
    }
    with engine.begin() as connection:
        connection.execute(
            insert(github_outbox_events).values(
                id=eid,
                aggregate_type="issue_intake",
                aggregate_id=aggregate_id if aggregate_id is not None else uuid4(),
                event_type="WorkflowRequested",
                schema_version="1",
                payload=payload,
                occurred_at=now,
                published_at=None,
                attempts=0,
            )
        )
    return eid


def run_mvp_scenario(
    *,
    engine: Engine,
    specification_engine: SpecificationEngine | None = None,
    approval_gateway: InMemoryApprovalGateway | None = None,
    config: MvpScenarioConfig | None = None,
    clock: Clock | None = None,
    repository_id: int = 101,
    issue_number: int = 1,
    correlation_id: str = "mvp-scenario",
    idempotency_key: str | None = None,
    max_cycles: int = 100,
    auto_start_maintenance: bool = False,
    identity_provider: IdentityProviderPort | None = None,
    content_store_path: Path | None = None,
    llm_gateway: LlmGateway | None = None,
    llm_settings: LlmSettings | None = None,
    prompt_registry: PromptRegistry | None = None,
    llm_generation: LlmGenerationConfig | None = None,
) -> MvpScenarioResult:
    """Scénario automatisé : lance un WorkflowRequested de test et observe jusqu'à l'état final."""
    if auto_start_maintenance:
        raise ValueError("scenario observation requires synchronous maintenance cycles (auto_start_maintenance=False)")
    runtime_clock = clock if clock is not None else SystemClock()
    active_config = config if config is not None else MvpScenarioConfig()
    if active_config.simulated_approvals_enabled:
        if specification_engine is None:
            raise ValueError("simulated MVP scenario requires specification_engine")
        mvp = build_mvp_runtime(
            engine=engine,
            specification_engine=specification_engine,
            approval_gateway=approval_gateway,
            config=active_config,
            clock=runtime_clock,
            auto_start_maintenance=False,
            llm_gateway=llm_gateway,
            llm_settings=llm_settings,
            prompt_registry=prompt_registry,
            llm_generation=llm_generation,
        )
    else:
        del specification_engine, approval_gateway
        if identity_provider is None or content_store_path is None:
            raise ValueError(
                "persisted MVP scenario requires identity_provider and content_store_path "
                "(or set simulated_approvals_enabled=True for legacy MVP-1 simulation)"
            )
        mvp = build_persisted_mvp_runtime(
            engine=engine,
            content_store_path=content_store_path,
            identity_provider=identity_provider,
            config=active_config,
            clock=runtime_clock,
            auto_start_maintenance=False,
            llm_gateway=llm_gateway,
            llm_settings=llm_settings,
            prompt_registry=prompt_registry,
            llm_generation=llm_generation,
        )
    seed_workflow_requested(
        engine,
        runtime_clock.now(),
        repository_id=repository_id,
        issue_number=issue_number,
        idempotency_key=idempotency_key,
        correlation_id=correlation_id,
    )
    cycle_stats: list[MaintenanceCycleStats] = []
    last_view: WorkflowRunView | None = None
    for cycle in range(1, max_cycles + 1):
        stats = mvp.runtime.maintenance_runner.run_once()
        cycle_stats.append(stats)
        last_view = mvp.runtime.orchestrator.get_latest_workflow_for_issue(repository_id, issue_number)
        if last_view is not None and last_view.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"):
            return MvpScenarioResult(
                workflow=last_view,
                cycles=cycle,
                mvp=mvp,
                cycle_stats=tuple(cycle_stats),
            )
    state = last_view.state if last_view is not None else "NO_WORKFLOW"
    raise RuntimeError(f"MVP scenario did not reach a final state within {max_cycles} cycles (last state: {state})")
