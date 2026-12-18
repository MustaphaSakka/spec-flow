from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import ValidationError

from ...event_delivery.application.contracts import (
    InboxMessage,
    LeaseContext,
    LeaseLostError,
    PermanentMessageError,
    TransientMessageError,
)
from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.errors import InvalidTransitionError
from ..domain.model import WorkflowRun, WorkflowStep
from ..domain.state_machine import is_terminal
from ..domain.value_objects import (
    DEFAULT_ACTIVE_STEP_BY_STATE,
    SUSPENDED_STATES,
    CycleNumber,
    WorkflowLimits,
    WorkflowRunId,
    WorkflowState,
)
from .contracts import (
    AbandonWorkflowCommand,
    ApprovalEventPayload,
    ArtifactEventPayload,
    ArtifactRefPayload,
    CachedArtifactScope,
    CallerModel,
    CancelWorkflowCommand,
    RerunWorkflowCommand,
    ResumeEscalationCommand,
    WorkflowCommandResult,
    WorkflowOutboxEvent,
    WorkflowRequestedPayload,
    WorkflowTransitionRecord,
)
from .errors import (
    ApprovalPortRejectedError,
    ApprovalPortUnavailableError,
    IdempotencyConflictError,
    SddReferenceNotFoundError,
    SddUnavailableError,
    UnauthorizedWorkflowActorError,
    WorkflowConflictError,
    WorkflowNotFoundError,
)
from .ports import (
    ApprovalGateRequest,
    ApprovalPort,
    GatePolicy,
    SddPort,
    WorkflowLogger,
    WorkflowMetrics,
    WorkflowUnitOfWork,
    WorkflowUnitOfWorkFactory,
)
from .views import WorkflowRunView, workflow_to_view

SUPPORTED_EVENTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("github_integration", "WorkflowRequested"),
        ("specification", "ArtifactVersionCreated"),
        ("specification", "ValidationCompleted"),
        ("specification", "ArtifactValidated"),
        ("specification", "ArtifactApproved"),
        ("specification", "ArtifactSuperseded"),
        ("specification", "ArtifactBecameStale"),
        ("specification", "ApprovalBindingInvalidated"),
        ("specification", "ExternalReferenceLinked"),
        ("human_approval", "ApprovalRequested"),
        ("human_approval", "ApprovalGranted"),
        ("human_approval", "ApprovalRejected"),
        ("human_approval", "ApprovalExpired"),
        ("human_approval", "ApprovalRevoked"),
    }
)
_GATE_REQUIRED_ARTIFACT_TYPES = frozenset(
    {"FUNCTIONAL_SPECIFICATION", "TECHNICAL_SPECIFICATION", "ARCHITECTURE_DOCUMENT", "IMPLEMENTATION_PLAN"}
)
_OPERATOR_ROLES = frozenset({"maintainer", "operator"})


class DefaultGatePolicy:
    def requires_approval(self, artifact_type: str) -> bool:
        return artifact_type in _GATE_REQUIRED_ARTIFACT_TYPES


@dataclass(frozen=True, slots=True)
class WorkflowConfig:
    profile_key: str = "minimal"
    profile_version: int = 1
    max_attempts_per_step: int = 3
    max_steps: int | None = None
    max_duration_seconds: int | None = None
    pr_gate_enabled: bool = True
    max_correction_iterations: int = 3

    def __post_init__(self) -> None:
        if self.max_correction_iterations <= 0:
            raise ValueError("max_correction_iterations must be positive")


class WorkflowOrchestratorService:
    """Machines à états, consommation d'événements et commandes du Workflow Orchestrator (M3.1)."""

    def __init__(
        self,
        *,
        uow_factory: WorkflowUnitOfWorkFactory,
        sdd: SddPort,
        clock: Clock,
        id_generator: IdGenerator,
        logger: WorkflowLogger,
        metrics: WorkflowMetrics,
        config: WorkflowConfig | None = None,
        gate_policy: GatePolicy | None = None,
        approval_port: ApprovalPort | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._sdd = sdd
        self._clock = clock
        self._ids = id_generator
        self._logger = logger
        self._metrics = metrics
        self._config = config or WorkflowConfig()
        self._gate_policy = gate_policy or DefaultGatePolicy()
        self._approval_port = approval_port
        self._tracer = tracer if tracer is not None else NoOpTracer()

    # ------------------------------------------------------------------ events

    def handle(self, message: InboxMessage, lease: LeaseContext) -> None:
        self.handle_event(message, lease)

    def handle_event(self, message: InboxMessage, lease: LeaseContext) -> None:
        key = (message.envelope.source_module, message.envelope.event_type)
        if message.envelope.schema_version != "1":
            raise PermanentMessageError("unsupported_schema_version")
        if key not in SUPPORTED_EVENTS:
            raise PermanentMessageError("unsupported_event_type")
        started = time.perf_counter()
        uow = self._uow_factory.create()
        uow.begin()
        now = self._clock.now()
        try:
            if key == ("github_integration", "WorkflowRequested"):
                self._handle_workflow_requested(uow, message, now)
            elif message.envelope.source_module == "specification":
                self._handle_specification_event(uow, message, now)
            elif message.envelope.source_module == "human_approval":
                self._handle_approval_event(uow, message, now)
            if not uow.inbox.mark_processed(message.id, lease.owner, lease.epoch, now):
                raise LeaseLostError("inbox lease was lost before confirmation")
            uow.commit()
            self._metrics.increment("workflow_events_processed_total")
            self._metrics.observe_seconds("workflow_event_processing_seconds", time.perf_counter() - started)
            self._logger.info(
                "workflow_event_processed",
                source_module=message.envelope.source_module,
                event_type=message.envelope.event_type,
                event_id=str(message.envelope.event_id),
                correlation_id=message.envelope.correlation_id,
                inbox_id=str(message.id),
            )
        except LeaseLostError:
            uow.rollback()
            self._metrics.increment("workflow_event_lease_lost_total")
            raise
        except (PermanentMessageError, TransientMessageError):
            uow.rollback()
            raise
        except Exception as exc:
            uow.rollback()
            if isinstance(exc, SddReferenceNotFoundError):
                raise PermanentMessageError("sdd_reference_not_found") from exc
            if isinstance(exc, SddUnavailableError):
                raise TransientMessageError("sdd_unavailable") from exc
            if isinstance(exc, ValidationError):
                raise PermanentMessageError("invalid_payload") from exc
            self._logger.error(
                "workflow_event_processing_error",
                source_module=message.envelope.source_module,
                event_type=message.envelope.event_type,
                event_id=str(message.envelope.event_id),
                error_type=type(exc).__name__,
            )
            raise TransientMessageError(f"unexpected:{type(exc).__name__}") from exc

    def _handle_workflow_requested(self, uow: WorkflowUnitOfWork, message: InboxMessage, now: datetime) -> None:
        try:
            payload = WorkflowRequestedPayload.model_validate(message.envelope.payload)
        except ValidationError as exc:
            raise PermanentMessageError("invalid_payload") from exc
        if (
            uow.find_workflow_by_request_event(message.envelope.event_id) is not None
            or uow.find_workflow_by_idempotency_key(payload.idempotency_key) is not None
        ):
            self._logger.info("workflow_intake_duplicate", event_id=str(message.envelope.event_id))
            return
        repository_id = payload.repository.id
        issue_number = payload.issue.number
        if uow.find_active_workflow_by_issue(repository_id, issue_number) is not None:
            self._logger.info(
                "workflow_intake_active_duplicate", repository_id=repository_id, issue_number=issue_number
            )
            return
        scope_id = uuid5(NAMESPACE_URL, f"specflow:scope:{repository_id}:{issue_number}")
        try:
            scope_id = self._sdd.create_scope(
                scope_id=scope_id,
                project_key=f"github:{repository_id}",
                change_key=f"issue:{issue_number}",
                profile_key=self._config.profile_key,
                profile_version=self._config.profile_version,
                idempotency_key=_sdd_idempotency_key("scope", scope_id, payload.idempotency_key),
            )
        except SddReferenceNotFoundError as exc:
            raise PermanentMessageError("sdd_scope_configuration_missing") from exc
        except SddUnavailableError as exc:
            raise TransientMessageError("sdd_unavailable") from exc
        run = WorkflowRun.create_received(
            workflow_run_id=WorkflowRunId(self._ids.new_uuid()),
            repository_id=repository_id,
            issue_number=issue_number,
            source_intake_id=payload.intake_id,
            source_delivery_id=payload.delivery_id,
            request_event_id=message.envelope.event_id,
            request_idempotency_key=payload.idempotency_key,
            scope_id=scope_id,
            correlation_id=payload.correlation_id,
            cycle=CycleNumber(1),
            previous_workflow_run_id=None,
            limits=WorkflowLimits(
                max_attempts_per_step=self._config.max_attempts_per_step,
                max_steps=self._config.max_steps,
                max_duration_seconds=self._config.max_duration_seconds,
            ),
            now=now,
            issue_context=_issue_context_payload(payload, message.envelope.payload),
        )
        try:
            self._perform_transition(
                uow,
                run,
                WorkflowState.ANALYZING,
                "WorkflowRequested",
                actor_id=message.envelope.source_module,
                now=now,
                reason_code="workflow_requested",
                causation_id=str(message.envelope.event_id),
                created=True,
            )
        except WorkflowConflictError:
            self._logger.info("workflow_intake_conflict_duplicate", event_id=str(message.envelope.event_id))
            return
        self._metrics.increment("workflows_created_total")

    def _handle_specification_event(self, uow: WorkflowUnitOfWork, message: InboxMessage, now: datetime) -> None:
        try:
            payload = ArtifactEventPayload.model_validate(message.envelope.payload)
        except ValidationError as exc:
            raise PermanentMessageError("invalid_payload") from exc
        event_type = message.envelope.event_type
        if event_type in ("ArtifactVersionCreated", "ValidationCompleted", "ExternalReferenceLinked"):
            self._logger.info("workflow_event_ignored", event_type=event_type)
            return
        if payload.scope_id is not None:
            scope_id = payload.scope_id
            artifact_type = payload.artifact_type or ""
            if event_type in ("ArtifactValidated", "ArtifactApproved") and not artifact_type:
                raise PermanentMessageError("missing_artifact_type")
            if payload.artifact_ref is not None and artifact_type:
                self._cache_artifact_scope(uow, payload.artifact_ref.artifact_id, scope_id, artifact_type, now)
        else:
            if payload.artifact_ref is None:
                raise PermanentMessageError("missing_artifact_ref")
            scope_id, artifact_type = self._resolve_artifact_scope(uow, payload.artifact_ref.artifact_id, now)
        active = uow.find_active_workflow_by_scope(scope_id)
        if active is None:
            self._logger.info("workflow_event_no_active_workflow", scope_id=str(scope_id), event_type=event_type)
            return
        run = uow.get_workflow(active.id.value, for_update=True)
        if run is None:
            return
        if self._enforce_duration_limit(uow, run, now):
            return
        if event_type == "ArtifactValidated":
            self._apply_artifact_validated(uow, run, artifact_type, message, now, payload)
        elif event_type == "ArtifactApproved":
            self._apply_artifact_approved(uow, run, artifact_type, message, now)
        elif event_type in ("ArtifactSuperseded", "ArtifactBecameStale"):
            self._escalate_if_active(
                uow,
                run,
                "specification",
                event_type,
                event_id=message.envelope.event_id,
                now=now,
                reason_code="UPSTREAM_ARTIFACT_STALE",
            )
        elif event_type == "ApprovalBindingInvalidated":
            status = (payload.status or "INVALIDATED").upper()
            self._escalate_if_active(
                uow,
                run,
                "specification",
                event_type,
                event_id=message.envelope.event_id,
                now=now,
                reason_code=f"APPROVAL_BINDING_{status}",
            )

    def _apply_artifact_validated(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        artifact_type: str,
        message: InboxMessage,
        now: datetime,
        payload: ArtifactEventPayload,
    ) -> None:
        applied = 0
        while applied < 2:
            if run.state is WorkflowState.ANALYZING and artifact_type in ("PRD", "FUNCTIONAL_SPECIFICATION"):
                self._perform_transition(
                    uow,
                    run,
                    WorkflowState.SPECIFYING,
                    "ArtifactValidated",
                    actor_id=message.envelope.source_module,
                    now=now,
                    reason_code=f"{artifact_type.lower()}_validated",
                    causation_id=str(message.envelope.event_id),
                )
                applied += 1
                if artifact_type == "PRD":
                    return
                continue
            if run.state is WorkflowState.SPECIFYING and artifact_type in (
                "FUNCTIONAL_SPECIFICATION",
                "TECHNICAL_SPECIFICATION",
            ):
                target = (
                    WorkflowState.AWAITING_SPEC_APPROVAL
                    if self._gate_policy.requires_approval(artifact_type)
                    else WorkflowState.ARCHITECTING
                )
                self._perform_transition(
                    uow,
                    run,
                    target,
                    "ArtifactValidated",
                    actor_id=message.envelope.source_module,
                    now=now,
                    reason_code=f"{artifact_type.lower()}_validated",
                    causation_id=str(message.envelope.event_id),
                )
                if target is WorkflowState.AWAITING_SPEC_APPROVAL:
                    self._request_artifact_gate(
                        run,
                        gate_type="SPEC",
                        step_name="specify",
                        artifact_type=artifact_type,
                        payload=payload,
                        message=message,
                        now=now,
                    )
                return
            if run.state is WorkflowState.ARCHITECTING and artifact_type in (
                "ARCHITECTURE_DOCUMENT",
                "TECHNICAL_SPECIFICATION",
            ):
                if self._config.profile_key == "mvp" and not self._architecture_artifacts_complete(run.scope_id):
                    self._logger.info(
                        "workflow_architecture_artifacts_waiting",
                        workflow_run_id=str(run.id.value),
                        artifact_type=artifact_type,
                    )
                    return
                self._perform_transition(
                    uow,
                    run,
                    WorkflowState.PLANNING,
                    "ArtifactValidated",
                    actor_id=message.envelope.source_module,
                    now=now,
                    reason_code="architecture_validated",
                    causation_id=str(message.envelope.event_id),
                )
                return
            if run.state is WorkflowState.PLANNING and artifact_type == "IMPLEMENTATION_PLAN":
                target = (
                    WorkflowState.AWAITING_PLAN_APPROVAL
                    if self._gate_policy.requires_approval(artifact_type)
                    else WorkflowState.IMPLEMENTING
                )
                self._perform_transition(
                    uow,
                    run,
                    target,
                    "ArtifactValidated",
                    actor_id=message.envelope.source_module,
                    now=now,
                    reason_code="implementation_plan_validated",
                    causation_id=str(message.envelope.event_id),
                )
                if target is WorkflowState.AWAITING_PLAN_APPROVAL:
                    self._request_artifact_gate(
                        run,
                        gate_type="PLAN",
                        step_name="plan",
                        artifact_type=artifact_type,
                        payload=payload,
                        message=message,
                        now=now,
                    )
                return
            self._logger.info(
                "workflow_artifact_validated_ignored",
                workflow_run_id=str(run.id.value),
                state=run.state.value,
                artifact_type=artifact_type,
            )
            return

    def _request_artifact_gate(
        self,
        run: WorkflowRun,
        *,
        gate_type: str,
        step_name: str,
        artifact_type: str,
        payload: ArtifactEventPayload,
        message: InboxMessage,
        now: datetime,
    ) -> None:
        del now
        if self._approval_port is None:
            return
        ref = payload.artifact_ref
        if ref is None or payload.version_id is None:
            raise PermanentMessageError("missing_artifact_ref")
        step_id = None
        for step in reversed(run.steps):
            if step.step_name.value == step_name:
                step_id = step.id.value
                break
        request = ApprovalGateRequest(
            workflow_run_id=run.id.value,
            workflow_step_id=step_id,
            step_name=step_name,
            gate_type=gate_type,
            scope_id=run.scope_id,
            artifact_id=ref.artifact_id,
            artifact_type=artifact_type,
            artifact_version=ref.version,
            artifact_version_id=payload.version_id,
            content_hash=ref.content_hash,
            schema_version=ref.schema_version,
            correlation_id=run.correlation_id,
            idempotency_key=(
                f"approval-gate:{run.id.value}:{gate_type}:{ref.artifact_id}:"
                f"v{ref.version}:{ref.content_hash}"
            ),
        )
        try:
            handle = self._approval_port.request_approval(request)
        except ApprovalPortRejectedError as exc:
            self._logger.error(
                "workflow_approval_request_rejected",
                workflow_run_id=str(run.id.value),
                gate_type=gate_type,
                error_message=str(exc),
            )
            raise PermanentMessageError("approval_request_rejected") from exc
        except ApprovalPortUnavailableError as exc:
            self._logger.error(
                "workflow_approval_request_unavailable",
                workflow_run_id=str(run.id.value),
                gate_type=gate_type,
                error_message=str(exc),
            )
            raise TransientMessageError("approval_service_unavailable") from exc
        except Exception as exc:
            self._logger.error(
                "workflow_approval_request_failed",
                workflow_run_id=str(run.id.value),
                gate_type=gate_type,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            raise TransientMessageError(f"approval_port_error:{type(exc).__name__}") from exc
        self._logger.info(
            "workflow_approval_requested",
            workflow_run_id=str(run.id.value),
            gate_type=gate_type,
            request_id=handle.request_id,
            correlation_id=run.correlation_id,
            causation_event_id=str(message.envelope.event_id),
        )

    def _apply_artifact_approved(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        artifact_type: str,
        message: InboxMessage,
        now: datetime,
    ) -> None:
        if run.state is WorkflowState.AWAITING_SPEC_APPROVAL and artifact_type in (
            "FUNCTIONAL_SPECIFICATION",
            "TECHNICAL_SPECIFICATION",
        ):
            run.set_feedback(None, now)
            self._perform_transition(
                uow,
                run,
                WorkflowState.ARCHITECTING,
                "ArtifactApproved",
                actor_id=message.envelope.source_module,
                now=now,
                reason_code="spec_approved",
                causation_id=str(message.envelope.event_id),
            )
            return
        if run.state is WorkflowState.AWAITING_PLAN_APPROVAL and artifact_type == "IMPLEMENTATION_PLAN":
            run.set_feedback(None, now)
            self._perform_transition(
                uow,
                run,
                WorkflowState.IMPLEMENTING,
                "ArtifactApproved",
                actor_id=message.envelope.source_module,
                now=now,
                reason_code="plan_approved",
                causation_id=str(message.envelope.event_id),
            )
            return
        self._logger.info(
            "workflow_artifact_approved_ignored",
            workflow_run_id=str(run.id.value),
            state=run.state.value,
            artifact_type=artifact_type,
        )

    def _handle_approval_event(self, uow: WorkflowUnitOfWork, message: InboxMessage, now: datetime) -> None:
        try:
            payload = ApprovalEventPayload.model_validate(message.envelope.payload)
        except ValidationError as exc:
            raise PermanentMessageError("invalid_payload") from exc
        event_type = message.envelope.event_type
        target = payload.target
        if target.type == "WORKFLOW_GATE":
            if target.workflow_run_id is None:
                raise PermanentMessageError("missing_workflow_run_id")
            run = uow.get_workflow(target.workflow_run_id, for_update=True)
            if run is None:
                raise PermanentMessageError("workflow_not_found")
            if self._enforce_duration_limit(uow, run, now):
                return
        else:
            scope_id = target.scope_id
            if scope_id is None and target.artifact_ref is not None:
                scope_id, _artifact_type = self._resolve_artifact_scope(uow, target.artifact_ref.artifact_id, now)
            if scope_id is None:
                raise PermanentMessageError("missing_scope_or_artifact")
            active = uow.find_active_workflow_by_scope(scope_id)
            if active is None:
                self._logger.info("approval_event_no_active_workflow", scope_id=str(scope_id), event_type=event_type)
                return
            run = uow.get_workflow(active.id.value, for_update=True)
            if run is None:
                return
            if self._enforce_duration_limit(uow, run, now):
                return
        if event_type == "ApprovalRequested":
            self._logger.info("approval_event_requested_observed", workflow_run_id=str(run.id.value))
            return
        if event_type == "ApprovalGranted":
            if target.type == "WORKFLOW_GATE":
                self._apply_workflow_gate_granted(uow, run, target.gate_key, message, now)
            else:
                self._logger.info("approval_granted_artifact_forwarded_to_sdd", workflow_run_id=str(run.id.value))
            return
        if event_type == "ApprovalRejected":
            self._apply_rejection(uow, run, target.type, target.gate_key, message, now)
            return
        if event_type in ("ApprovalExpired", "ApprovalRevoked"):
            reason = "APPROVAL_EXPIRED" if event_type == "ApprovalExpired" else "APPROVAL_REVOKED"
            self._escalate_if_active(
                uow,
                run,
                "human_approval",
                event_type,
                event_id=message.envelope.event_id,
                now=now,
                reason_code=reason,
            )

    def _apply_workflow_gate_granted(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        gate_key: str | None,
        message: InboxMessage,
        now: datetime,
    ) -> None:
        target: WorkflowState | None = None
        if run.state is WorkflowState.AWAITING_PR_APPROVAL:
            target = WorkflowState.CREATING_PR
        elif run.state is WorkflowState.AWAITING_SPEC_APPROVAL:
            target = WorkflowState.ARCHITECTING
        elif run.state is WorkflowState.AWAITING_PLAN_APPROVAL:
            target = WorkflowState.IMPLEMENTING
        elif run.state is WorkflowState.ESCALATED:
            key = (gate_key or "").upper()
            if key in ("RESUME_PLANNING", "PLANNING"):
                target = WorkflowState.PLANNING
            elif key in ("RESUME_IMPLEMENTING", "IMPLEMENTING"):
                target = WorkflowState.IMPLEMENTING
        if target is None:
            self._logger.info(
                "approval_granted_ignored",
                workflow_run_id=str(run.id.value),
                state=run.state.value,
                gate_key=gate_key,
            )
            return
        try:
            run.set_feedback(None, now)
            self._perform_transition(
                uow,
                run,
                target,
                "ApprovalGranted",
                actor_id="human_approval",
                now=now,
                reason_code="workflow_gate_granted",
                causation_id=str(message.envelope.event_id),
            )
        except InvalidTransitionError:
            self._logger.info("approval_granted_transition_rejected", workflow_run_id=str(run.id.value))

    def _apply_rejection(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        target_type: str,
        gate_key: str | None,
        message: InboxMessage,
        now: datetime,
    ) -> None:
        target: WorkflowState | None = None
        if run.state is WorkflowState.AWAITING_SPEC_APPROVAL:
            target = WorkflowState.SPECIFYING
        elif run.state is WorkflowState.AWAITING_PLAN_APPROVAL:
            target = WorkflowState.PLANNING
        elif run.state is WorkflowState.AWAITING_PR_APPROVAL:
            target = WorkflowState.PLANNING if (gate_key or "").upper() == "SCOPE" else WorkflowState.IMPLEMENTING
        if target is None:
            self._logger.info(
                "approval_rejected_ignored",
                workflow_run_id=str(run.id.value),
                state=run.state.value,
                target_type=target_type,
            )
            return
        reason = message.envelope.payload.get("reason")
        feedback = {
            "source": "approval_rejected",
            "gate_key": gate_key,
            "target_type": target_type,
            "reason": reason if isinstance(reason, str) else "approval_rejected",
        }
        if int(run.iteration_counts.get("correction", 0)) >= self._config.max_correction_iterations:
            try:
                self._perform_transition(
                    uow,
                    run,
                    WorkflowState.ESCALATED,
                    "ApprovalRejected",
                    actor_id="human_approval",
                    now=now,
                    reason_code="ITERATIONS_EXHAUSTED",
                    causation_id=str(message.envelope.event_id),
                )
            except InvalidTransitionError:
                self._logger.info("approval_rejected_escalation_rejected", workflow_run_id=str(run.id.value))
            return
        try:
            run.record_correction(now)
            run.set_feedback(feedback, now)
            self._perform_transition(
                uow,
                run,
                target,
                "ApprovalRejected",
                actor_id="human_approval",
                now=now,
                reason_code="approval_rejected",
                causation_id=str(message.envelope.event_id),
            )
        except InvalidTransitionError:
            self._logger.info("approval_rejected_transition_rejected", workflow_run_id=str(run.id.value))

    def _escalate_if_active(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        actor_id: str,
        trigger: str,
        *,
        event_id: UUID,
        now: datetime,
        reason_code: str,
    ) -> None:
        if is_terminal(run.state) or run.state is WorkflowState.ESCALATED:
            self._logger.info("workflow_escalation_ignored", workflow_run_id=str(run.id.value), state=run.state.value)
            return
        try:
            self._perform_transition(
                uow,
                run,
                WorkflowState.ESCALATED,
                trigger,
                actor_id=actor_id,
                now=now,
                reason_code=reason_code,
                causation_id=str(event_id),
            )
            self._metrics.increment("workflows_escalated_total")
        except InvalidTransitionError:
            self._logger.info(
                "workflow_escalation_transition_rejected",
                workflow_run_id=str(run.id.value),
                state=run.state.value,
                trigger=trigger,
            )

    def _enforce_duration_limit(self, uow: WorkflowUnitOfWork, run: WorkflowRun, now: datetime) -> bool:
        max_duration = run.limits.max_duration_seconds
        if (
            max_duration is None
            or is_terminal(run.state)
            or run.state is WorkflowState.ESCALATED
            or (now - run.created_at).total_seconds() <= max_duration
        ):
            return False
        try:
            self._perform_transition(
                uow,
                run,
                WorkflowState.ESCALATED,
                "MaxDurationExceeded",
                actor_id="workflow_orchestrator",
                now=now,
                reason_code="MAX_DURATION_EXCEEDED",
            )
        except InvalidTransitionError:
            self._logger.warning(
                "workflow_duration_limit_transition_rejected",
                workflow_run_id=str(run.id.value),
                state=run.state.value,
            )
            return False
        self._metrics.increment("workflows_duration_exceeded_total")
        self._logger.warning(
            "workflow_duration_limit_exceeded",
            workflow_run_id=str(run.id.value),
            state=run.state.value,
            max_duration_seconds=max_duration,
        )
        return True

    def _architecture_artifacts_complete(self, scope_id: UUID) -> bool:
        snapshots = self._sdd.list_artifacts(scope_id)
        required = {"ARCHITECTURE_DOCUMENT", "TECHNICAL_SPECIFICATION"}
        validated_types = {
            snapshot.artifact_type
            for snapshot in snapshots
            if snapshot.status in ("VALIDATED", "APPROVED") and snapshot.freshness == "FRESH"
        }
        return required <= validated_types

    @staticmethod
    def _cache_artifact_scope(
        uow: WorkflowUnitOfWork,
        artifact_id: UUID,
        scope_id: UUID,
        artifact_type: str,
        now: datetime,
    ) -> None:
        if uow.get_cached_artifact_scope(artifact_id) is not None:
            return
        uow.save_cached_artifact_scope(
            CachedArtifactScope(
                artifact_id=artifact_id,
                scope_id=scope_id,
                artifact_type=artifact_type,
                resolved_at=now,
            )
        )

    def _resolve_artifact_scope(self, uow: WorkflowUnitOfWork, artifact_id: UUID, now: datetime) -> tuple[UUID, str]:
        cached = uow.get_cached_artifact_scope(artifact_id)
        if cached is not None:
            return cached.scope_id, cached.artifact_type
        try:
            resolved = self._sdd.get_artifact_scope(artifact_id)
        except SddUnavailableError as exc:
            raise TransientMessageError("sdd_unavailable") from exc
        except SddReferenceNotFoundError as exc:
            raise PermanentMessageError("artifact_reference_not_found") from exc
        if resolved is None:
            raise PermanentMessageError("artifact_reference_not_found")
        scope_id, artifact_type = resolved
        self._cache_artifact_scope(uow, artifact_id, scope_id, artifact_type, now)
        self._metrics.increment("artifact_scope_cache_misses_total")
        return scope_id, artifact_type

    # ------------------------------------------------------------------ transitions

    def _perform_transition(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        to_state: WorkflowState,
        trigger: str,
        *,
        actor_id: str,
        now: datetime,
        reason_code: str | None = None,
        causation_id: str | None = None,
        created: bool = False,
    ) -> WorkflowStep | None:
        from_state = run.state
        with self._tracer.start_span(
            "workflow.transition",
            span_attributes(
                workflow_run_id=str(run.id.value),
                correlation_id=run.correlation_id,
                from_state=from_state.value,
                to_state=to_state.value,
                trigger=trigger,
                actor_id=actor_id,
                reason_code=reason_code,
            ),
        ) as span:
            run.transition(to_state, trigger, now, reason_code=reason_code)
            for active_step in run.steps:
                if active_step.is_active:
                    active_step.cancel(now)
            step = run.schedule_active_step(now) if to_state in DEFAULT_ACTIVE_STEP_BY_STATE else None
            uow.save_workflow(run, created=created)
            uow.append_transition(
                WorkflowTransitionRecord(
                    workflow_run_id=run.id.value,
                    occurred_at=now,
                    trigger=trigger,
                    from_state=from_state.value,
                    to_state=to_state.value,
                    actor_id=actor_id,
                    correlation_id=run.correlation_id,
                    reason_code=reason_code,
                    details={"trigger": trigger},
                )
            )
            if from_state is WorkflowState.RECEIVED:
                self._emit_event(
                    uow,
                    run,
                    "WorkflowStarted",
                    now,
                    {"previous_state": from_state.value, "state": to_state.value},
                    causation_id=causation_id,
                )
            if to_state in SUSPENDED_STATES:
                self._emit_event(
                    uow,
                    run,
                    "WorkflowSuspended",
                    now,
                    {
                        "previous_state": from_state.value,
                        "state": to_state.value,
                        "reason_code": reason_code,
                    },
                    causation_id=causation_id,
                )
            elif from_state in SUSPENDED_STATES:
                self._emit_event(
                    uow,
                    run,
                    "WorkflowResumed",
                    now,
                    {"previous_state": from_state.value, "state": to_state.value, "reason_code": reason_code},
                    causation_id=causation_id,
                )
            if to_state is WorkflowState.ESCALATED:
                self._emit_event(
                    uow,
                    run,
                    "WorkflowEscalated",
                    now,
                    {"previous_state": from_state.value, "state": to_state.value, "reason_code": reason_code},
                    causation_id=causation_id,
                )
            elif to_state is WorkflowState.COMPLETED:
                self._emit_event(
                    uow,
                    run,
                    "WorkflowCompleted",
                    now,
                    {"previous_state": from_state.value, "state": to_state.value},
                    causation_id=causation_id,
                )
            elif to_state is WorkflowState.FAILED:
                self._emit_event(
                    uow,
                    run,
                    "WorkflowFailed",
                    now,
                    {"previous_state": from_state.value, "state": to_state.value, "reason_code": reason_code},
                    causation_id=causation_id,
                )
            elif to_state is WorkflowState.CANCELLED:
                self._emit_event(
                    uow,
                    run,
                    "WorkflowCancelled",
                    now,
                    {"previous_state": from_state.value, "state": to_state.value, "reason_code": reason_code},
                    causation_id=causation_id,
                )
            if step is not None:
                self._emit_event(
                    uow,
                    run,
                    "StepScheduled",
                    now,
                    {
                        "step_id": str(step.id.value),
                        "step_name": step.step_name.value,
                        "attempt": step.attempt,
                        "previous_state": from_state.value,
                        "state": to_state.value,
                    },
                    causation_id=causation_id,
                )
            self._metrics.increment("workflow_transitions_total")
            self._logger.info(
                "workflow_transition",
                workflow_run_id=str(run.id.value),
                from_state=from_state.value,
                to_state=to_state.value,
                trigger=trigger,
                correlation_id=run.correlation_id,
            )
            if step is not None:
                span.set_attribute("step_id", str(step.id.value))
                span.set_attribute("step_name", step.step_name.value)
                span.set_attribute("attempt", step.attempt)
            span.set_attribute("outcome", "applied")
            return step

    def _emit_event(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        event_type: str,
        now: datetime,
        extra: dict[str, Any],
        *,
        causation_id: str | None = None,
    ) -> None:
        payload: dict[str, Any] = {
            "workflow_run_id": str(run.id.value),
            "scope_id": str(run.scope_id),
            "state": run.state.value,
            "correlation_id": run.correlation_id,
        }
        if causation_id is not None:
            payload["causation_id"] = causation_id
        payload.update(extra)
        uow.append_outbox_event(
            WorkflowOutboxEvent(
                id=self._ids.new_uuid(),
                aggregate_type="workflow_run",
                aggregate_id=run.id.value,
                event_type=event_type,
                schema_version="1",
                payload=payload,
                occurred_at=now,
            )
        )

    # ------------------------------------------------------------------ commands

    def cancel_workflow(self, command: CancelWorkflowCommand) -> WorkflowCommandResult:
        payload_hash = _command_hash(command.model_dump(mode="json"))
        self._authorize_human_operator(command.caller)
        uow = self._uow_factory.create()
        uow.begin()
        now = self._clock.now()
        try:
            cached = self._cached_command(uow, "CancelWorkflow", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return WorkflowCommandResult.model_validate(cached)
            run = self._require_workflow(uow, command.workflow_id, for_update=True)
            if command.expected_version is not None and run.revision != command.expected_version:
                raise WorkflowConflictError("workflow revision does not match expected_version")
            if is_terminal(run.state):
                raise InvalidTransitionError("workflow is already terminal")
            self._perform_transition(
                uow,
                run,
                WorkflowState.CANCELLED,
                "CancelWorkflow",
                actor_id=command.caller.actor_id,
                now=now,
                reason_code=command.reason,
            )
            result = WorkflowCommandResult(
                workflow_id=run.id.value,
                state=run.state.value,
                revision=run.revision,
                cycle=run.cycle.value,
            )
            self._save_command(
                uow, "CancelWorkflow", command.idempotency_key, command.caller.actor_id, payload_hash, result, now
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def rerun_workflow(self, command: RerunWorkflowCommand) -> WorkflowCommandResult:
        payload_hash = _command_hash(command.model_dump(mode="json"))
        self._authorize_human_operator(command.caller)
        uow = self._uow_factory.create()
        uow.begin()
        now = self._clock.now()
        try:
            cached = self._cached_command(uow, "RerunWorkflow", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return WorkflowCommandResult.model_validate(cached)
            previous = self._require_workflow(uow, command.previous_workflow_id, for_update=False)
            if not is_terminal(previous.state):
                raise InvalidTransitionError("only a terminal workflow can be rerun")
            if uow.find_active_workflow_by_issue(previous.repository_id, previous.issue_number) is not None:
                raise WorkflowConflictError("an active workflow already exists for this issue")
            next_cycle = previous.cycle.next()
            rerun_key = f"manual-rerun:{previous.id.value}:{next_cycle.value}"
            try:
                scope_id = self._sdd.create_scope(
                    scope_id=previous.scope_id,
                    project_key=f"github:{previous.repository_id}",
                    change_key=f"issue:{previous.issue_number}",
                    profile_key=self._config.profile_key,
                    profile_version=self._config.profile_version,
                    idempotency_key=_sdd_idempotency_key(
                        "rerun-scope", previous.scope_id, f"{previous.id.value}:{next_cycle.value}"
                    ),
                )
            except SddUnavailableError as exc:
                raise TransientMessageError("sdd_unavailable") from exc
            except SddReferenceNotFoundError as exc:
                raise WorkflowConflictError("sdd scope configuration unavailable") from exc
            run = WorkflowRun.create_received(
                workflow_run_id=WorkflowRunId(self._ids.new_uuid()),
                repository_id=previous.repository_id,
                issue_number=previous.issue_number,
                source_intake_id=previous.source_intake_id,
                source_delivery_id=previous.source_delivery_id,
                request_event_id=self._ids.new_uuid(),
                request_idempotency_key=rerun_key,
                scope_id=scope_id,
                correlation_id=previous.correlation_id,
                cycle=next_cycle,
                previous_workflow_run_id=previous.id,
                limits=previous.limits,
                now=now,
            )
            try:
                self._perform_transition(
                    uow,
                    run,
                    WorkflowState.ANALYZING,
                    "RerunWorkflow",
                    actor_id=command.caller.actor_id,
                    now=now,
                    reason_code="manual_rerun",
                    created=True,
                )
            except WorkflowConflictError as exc:
                raise WorkflowConflictError("concurrent workflow creation for this issue") from exc
            result = WorkflowCommandResult(
                workflow_id=run.id.value,
                state=run.state.value,
                revision=run.revision,
                cycle=run.cycle.value,
                created=True,
                previous_workflow_run_id=previous.id.value,
            )
            self._save_command(
                uow, "RerunWorkflow", command.idempotency_key, command.caller.actor_id, payload_hash, result, now
            )
            self._metrics.increment("workflows_rerun_total")
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def resume_escalation(self, command: ResumeEscalationCommand) -> WorkflowCommandResult:
        payload_hash = _command_hash(command.model_dump(mode="json"))
        self._authorize_human_operator(command.caller)
        uow = self._uow_factory.create()
        uow.begin()
        now = self._clock.now()
        try:
            cached = self._cached_command(uow, "ResumeEscalation", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return WorkflowCommandResult.model_validate(cached)
            run = self._require_workflow(uow, command.workflow_id, for_update=True)
            if command.expected_version is not None and run.revision != command.expected_version:
                raise WorkflowConflictError("workflow revision does not match expected_version")
            if run.state is not WorkflowState.ESCALATED:
                raise InvalidTransitionError("workflow is not escalated")
            target = WorkflowState(command.target_state)
            self._perform_transition(
                uow,
                run,
                target,
                "ResumeRequested",
                actor_id=command.caller.actor_id,
                now=now,
                reason_code="human_resume",
            )
            result = WorkflowCommandResult(
                workflow_id=run.id.value,
                state=run.state.value,
                revision=run.revision,
                cycle=run.cycle.value,
            )
            self._save_command(
                uow, "ResumeEscalation", command.idempotency_key, command.caller.actor_id, payload_hash, result, now
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def abandon_workflow(self, command: AbandonWorkflowCommand) -> WorkflowCommandResult:
        payload_hash = _command_hash(command.model_dump(mode="json"))
        self._authorize_human_operator(command.caller)
        uow = self._uow_factory.create()
        uow.begin()
        now = self._clock.now()
        try:
            cached = self._cached_command(uow, "AbandonWorkflow", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return WorkflowCommandResult.model_validate(cached)
            run = self._require_workflow(uow, command.workflow_id, for_update=True)
            if command.expected_version is not None and run.revision != command.expected_version:
                raise WorkflowConflictError("workflow revision does not match expected_version")
            if run.state is not WorkflowState.ESCALATED:
                raise InvalidTransitionError("only an escalated workflow can be abandoned")
            self._perform_transition(
                uow,
                run,
                WorkflowState.FAILED,
                "AbandonRequested",
                actor_id=command.caller.actor_id,
                now=now,
                reason_code=command.reason,
            )
            result = WorkflowCommandResult(
                workflow_id=run.id.value,
                state=run.state.value,
                revision=run.revision,
                cycle=run.cycle.value,
            )
            self._save_command(
                uow, "AbandonWorkflow", command.idempotency_key, command.caller.actor_id, payload_hash, result, now
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    # ------------------------------------------------------------------ queries/helpers

    def get_workflow(self, workflow_id: UUID) -> WorkflowRunView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            run = self._require_workflow(uow, workflow_id, for_update=False)
            return workflow_to_view(run)
        finally:
            uow.rollback()

    def get_latest_workflow_for_issue(self, repository_id: int, issue_number: int) -> WorkflowRunView | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            run = uow.find_latest_workflow_by_issue(repository_id, issue_number)
            return workflow_to_view(run) if run is not None else None
        finally:
            uow.rollback()

    @staticmethod
    def _authorize_human_operator(caller: CallerModel) -> None:
        if caller.kind == "HUMAN" and caller.role in _OPERATOR_ROLES:
            return
        raise UnauthorizedWorkflowActorError(
            "only a human maintainer/operator actor is authorized for workflow commands"
        )

    @staticmethod
    def _require_workflow(uow: WorkflowUnitOfWork, workflow_id: UUID, *, for_update: bool) -> WorkflowRun:
        run = uow.get_workflow(workflow_id, for_update=for_update)
        if run is None:
            raise WorkflowNotFoundError("workflow not found")
        return run

    @staticmethod
    def _cached_command(
        uow: WorkflowUnitOfWork, command_type: str, key: str, payload_hash: str
    ) -> dict[str, Any] | None:
        stored = uow.get_command(key)
        if stored is None:
            return None
        if stored.command_type != command_type or stored.payload_hash != payload_hash:
            raise IdempotencyConflictError("idempotency key already used with a different command or payload")
        return stored.result

    @staticmethod
    def _save_command(
        uow: WorkflowUnitOfWork,
        command_type: str,
        key: str,
        actor_id: str,
        payload_hash: str,
        result: WorkflowCommandResult,
        now: datetime,
    ) -> None:
        from .contracts import StoredCommand

        uow.save_command(
            StoredCommand(
                idempotency_key=key,
                command_type=command_type,
                actor_id=actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                created_at=now,
            )
        )


def _issue_context_payload(payload: WorkflowRequestedPayload, raw_event_payload: dict[str, Any]) -> dict[str, Any]:
    raw_issue = raw_event_payload.get("issue")
    raw_issue_dict = raw_issue if isinstance(raw_issue, dict) else {}
    title = (payload.issue.title or "").strip()[:512]
    body = (payload.issue.body or "").strip()[:16000]
    labels = [str(item)[:100] for item in payload.issue.labels][:50]
    content_hash = raw_issue_dict.get("contentHash") or raw_issue_dict.get("content_hash")
    return {
        "title": title,
        "body": body,
        "labels": labels,
        "html_url": payload.issue.html_url,
        "state": payload.issue.state,
        "repository_full_name": payload.repository.full_name,
        "content_hash": str(content_hash) if isinstance(content_hash, str) else None,
        "untrusted": True,
    }


def _sdd_idempotency_key(prefix: str, scope_id: UUID, raw: str) -> str:
    digest = sha256(f"{prefix}:{scope_id}:{raw}".encode()).hexdigest()
    return f"wf-{prefix}:{digest[:96]}"


def _command_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return "sha256:" + sha256(encoded).hexdigest()


_ = ArtifactRefPayload
