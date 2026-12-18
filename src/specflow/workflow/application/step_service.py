from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.errors import InvalidTransitionError, StepLeaseLostError
from ..domain.model import WorkflowRun, WorkflowStep
from ..domain.state_machine import is_terminal
from ..domain.value_objects import (
    DEFAULT_ACTIVE_STEP_BY_STATE,
    SUSPENDED_STATES,
    StepState,
    WorkflowState,
    WorkflowStepId,
)
from .contracts import (
    StepExecutionRequest,
    StepExecutionResult,
    StepExecutorOutcome,
    WorkflowOutboxEvent,
    WorkflowTransitionRecord,
)
from .errors import (
    ApprovalPortRejectedError,
    ApprovalPortUnavailableError,
    WorkflowNotFoundError,
)
from .orchestrator import WorkflowConfig
from .ports import (
    ApprovalGateRequest,
    ApprovalPort,
    SddPort,
    StepExecutorPort,
    WorkflowLogger,
    WorkflowMetrics,
    WorkflowUnitOfWork,
    WorkflowUnitOfWorkFactory,
)

_WORKFLOW_BLOCKING_WAIT_STATES: frozenset[WorkflowState] = frozenset(
    {
        WorkflowState.AWAITING_CLARIFICATION,
        WorkflowState.AWAITING_SPEC_APPROVAL,
        WorkflowState.AWAITING_PLAN_APPROVAL,
        WorkflowState.AWAITING_PR_APPROVAL,
        WorkflowState.ESCALATED,
    }
)


@dataclass(frozen=True, slots=True)
class StepRetryPolicy:
    base_seconds: float = 1.0
    cap_seconds: float = 60.0
    jitter_ratio: float = 0.2

    def __post_init__(self) -> None:
        if self.base_seconds <= 0 or self.cap_seconds < self.base_seconds:
            raise ValueError("invalid step retry base/cap seconds")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio must be within [0, 1]")

    def delay_seconds(self, attempt_number: int, rng: random.Random) -> float:
        if attempt_number < 1:
            attempt_number = 1
        raw = min(self.cap_seconds, self.base_seconds * (2 ** (attempt_number - 1)))
        jitter = raw * self.jitter_ratio
        return float(max(0.0, raw + rng.uniform(-jitter, jitter)))


@dataclass(frozen=True, slots=True)
class WorkflowStepServiceConfig:
    lease_ttl_seconds: int = 30
    heartbeat_interval_seconds: float = 10.0
    retry_policy: StepRetryPolicy = StepRetryPolicy()

    def __post_init__(self) -> None:
        if self.lease_ttl_seconds <= 0:
            raise ValueError("lease_ttl_seconds must be positive")
        if self.heartbeat_interval_seconds <= 0:
            raise ValueError("heartbeat_interval_seconds must be positive")


class WorkflowStepService:
    """Exécution des étapes, leases/fencing, retries et reprise après crash (M3.1)."""

    def __init__(
        self,
        *,
        uow_factory: WorkflowUnitOfWorkFactory,
        executor: StepExecutorPort | None,
        clock: Clock,
        id_generator: IdGenerator,
        logger: WorkflowLogger,
        metrics: WorkflowMetrics,
        config: WorkflowStepServiceConfig | None = None,
        worker_id: str | None = None,
        tracer: TechnicalTracer | None = None,
        sdd: SddPort | None = None,
        workflow_config: WorkflowConfig | None = None,
        approval_port: ApprovalPort | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._executor = executor
        self._clock = clock
        self._ids = id_generator
        self._logger = logger
        self._metrics = metrics
        self._config = config or WorkflowStepServiceConfig()
        self._worker_id = worker_id or f"workflow-worker:{uuid4().hex[:12]}"
        self._tracer = tracer if tracer is not None else NoOpTracer()
        self._sdd = sdd
        self._workflow_config = workflow_config or WorkflowConfig()
        self._approval_port = approval_port

    @property
    def worker_id(self) -> str:
        return self._worker_id

    # -------------------------------------------------------------- execution

    def run_once(self) -> bool:
        """Réclame et exécute au plus une étape PENDING due. Retourne False si aucune."""

        if self._executor is None:
            self._metrics.increment("workflow_step_executor_unavailable_total")
            self._logger.warning("workflow_step_executor_unavailable", lease_owner=self._worker_id)
            return False
        now = self._clock.now()
        claimed = self._claim_next_step(now)
        if isinstance(claimed, str):
            return True
        if claimed is None:
            return False
        run_id, step_id, lease_epoch, request = claimed
        stop_heartbeat = self._start_heartbeat(step_id, lease_epoch)
        started = time.perf_counter()
        executor = self._executor
        try:
            with self._tracer.start_span(
                "workflow.step.execute",
                span_attributes(
                    workflow_run_id=str(run_id),
                    step_id=str(step_id),
                    step_name=request.step_name,
                    attempt=request.attempt,
                    lease_epoch=lease_epoch,
                    correlation_id=request.correlation_id,
                ),
            ) as span:
                try:
                    if executor is None:  # pragma: no cover - guarded by run_once
                        raise RuntimeError("step executor unavailable")
                    result = executor.execute(request)
                except Exception as exc:  # résultat normalisé : erreur transitoire
                    span.record_exception(exc)
                    result = StepExecutionResult(
                        outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                        error_code="executor_exception",
                        error_message=type(exc).__name__,
                    )
                span.set_attribute("outcome", result.outcome.value)
                if result.error_code is not None:
                    span.set_attribute("error_code", result.error_code)
        finally:
            stop_heartbeat()
        self._metrics.observe_seconds("workflow_step_execution_seconds", time.perf_counter() - started)
        self._record_result(run_id, step_id, lease_epoch, result)
        return True

    def _claim_next_step(self, now: datetime) -> tuple[UUID, UUID, int, StepExecutionRequest] | str | None:
        for _ in range(10):
            claim_uow = self._uow_factory.create()
            claim_uow.begin()
            try:
                claim = claim_uow.find_claimable_step(now)
                if claim is None:
                    claim_uow.rollback()
                    return None
                run_id, step_id = claim
                run = claim_uow.get_workflow(run_id, for_update=True)
                if run is None:
                    claim_uow.rollback()
                    continue
                if self._duration_exceeded(run, now):
                    self._escalate_duration(claim_uow, run, now)
                    claim_uow.commit()
                    return "escalated"
                if not claim_uow.lock_step(step_id, skip_locked=True):
                    claim_uow.rollback()
                    continue
                try:
                    candidate_step = run.find_step(WorkflowStepId(step_id))
                except WorkflowNotFoundError:
                    claim_uow.rollback()
                    continue
                if candidate_step.state is not StepState.PENDING or (
                    candidate_step.next_attempt_at is not None and candidate_step.next_attempt_at > now
                ):
                    claim_uow.rollback()
                    continue
                step = run.claim_step(WorkflowStepId(step_id), self._worker_id, now, self._config.lease_ttl_seconds)
                lease_epoch = step.lease_epoch
                attempt_number = step.attempt
                request = StepExecutionRequest(
                    workflow_run_id=run.id.value,
                    step_id=step.id.value,
                    step_name=step.step_name.value,
                    attempt=attempt_number,
                    lease_epoch=lease_epoch,
                    correlation_id=run.correlation_id,
                    scope_id=run.scope_id,
                    repository_id=run.repository_id,
                    issue_number=run.issue_number,
                    workflow_state=run.state.value,
                    feedback=dict(run.feedback) if run.feedback is not None else None,
                    iteration_counts=dict(run.iteration_counts),
                    issue_context=dict(run.issue_context) if run.issue_context is not None else None,
                )
                claim_uow.save_workflow(run, created=False)
                claim_uow.commit()
                self._metrics.increment("workflow_steps_claimed_total")
                self._logger.info(
                    "workflow_step_claimed",
                    workflow_run_id=str(run_id),
                    step_id=str(step_id),
                    step_name=request.step_name,
                    attempt=attempt_number,
                    lease_epoch=lease_epoch,
                    lease_owner=self._worker_id,
                )
                return (run_id, step_id, lease_epoch, request)
            except Exception:
                claim_uow.rollback()
                raise
        return None

    def _record_result(
        self,
        run_id: UUID,
        step_id: UUID,
        lease_epoch: int,
        result: StepExecutionResult,
    ) -> None:
        uow = self._uow_factory.create()
        uow.begin()
        now = self._clock.now()
        try:
            run = uow.get_workflow(run_id, for_update=True)
            if run is None:
                raise WorkflowNotFoundError("workflow not found for step result")
            step = run.find_step(WorkflowStepId(step_id))
            original_attempt = step.current_attempt().attempt_number
            step_ref = WorkflowStepId(step_id)
            step_name = step.step_name.value

            if result.outcome is StepExecutorOutcome.SUCCEEDED:
                if step_name == "implement" and not any(
                    reference.kind == "CODE_CHANGE" for reference in result.external_references
                ):
                    result = StepExecutionResult(
                        outcome=StepExecutorOutcome.PERMANENT_ERROR,
                        error_code="MISSING_CODE_CHANGE",
                        error_message="Coding result must contain a CODE_CHANGE reference",
                        executor_ref=result.executor_ref,
                        details=result.details,
                    )
                elif step_name == "review" and not self._mvp_chain_complete(run.scope_id):
                    result = StepExecutionResult(
                        outcome=StepExecutorOutcome.PERMANENT_ERROR,
                        error_code="MVP_CHAIN_INCOMPLETE",
                        error_message="MVP artifact chain is incomplete before Pull Request",
                        executor_ref=result.executor_ref,
                        details=result.details,
                    )

            if result.outcome is StepExecutorOutcome.SUCCEEDED:
                run.complete_step(step_ref, self._worker_id, lease_epoch, now, result.executor_ref)
                self._emit_attempt_recorded(
                    uow,
                    run,
                    now,
                    step_id=step_id,
                    step_name=step_name,
                    attempt=original_attempt,
                    outcome="SUCCEEDED",
                    executor_ref=result.executor_ref,
                    result=result,
                )
                transition = self._success_transition(run, step_name, result)
                if transition is not None:
                    target, trigger, reason = transition
                    self._apply_transition(
                        uow,
                        run,
                        target,
                        trigger,
                        now=now,
                        reason_code=reason,
                        result=result,
                        clear_feedback=True,
                        step_name=step_name,
                        attempt=original_attempt,
                    )
                    if target is WorkflowState.AWAITING_PR_APPROVAL:
                        self._request_pr_gate_approval(run, step_id=step_id, now=now, result=result)
                else:
                    uow.save_workflow(run, created=False)
                self._confirm_fence(uow, step_id, lease_epoch)
                uow.commit()
                self._metrics.increment("workflow_steps_succeeded_total")
                self._logger.info(
                    "workflow_step_succeeded",
                    workflow_run_id=str(run_id),
                    step_id=str(step_id),
                    step_name=step_name,
                    attempt=original_attempt,
                    correlation_id=run.correlation_id,
                )
                return

            if result.outcome is StepExecutorOutcome.NEEDS_CORRECTION:
                error_code = result.error_code or "NEEDS_CORRECTION"
                run.fail_step(
                    step_ref,
                    self._worker_id,
                    lease_epoch,
                    error_code,
                    now,
                    retryable=False,
                    next_attempt_at=None,
                )
                self._emit_attempt_recorded(
                    uow,
                    run,
                    now,
                    step_id=step_id,
                    step_name=step_name,
                    attempt=original_attempt,
                    outcome="NEEDS_CORRECTION",
                    error_code=error_code,
                    result=result,
                )
                feedback = self._correction_feedback(step_name, error_code, result)
                max_corrections = self._workflow_config.max_correction_iterations
                if int(run.iteration_counts.get("correction", 0)) >= max_corrections:
                    self._apply_transition(
                        uow,
                        run,
                        WorkflowState.ESCALATED,
                        "CorrectionExhausted",
                        now=now,
                        reason_code="ITERATIONS_EXHAUSTED",
                        feedback=feedback,
                        result=result,
                        fallback_failed=True,
                        step_name=step_name,
                        attempt=original_attempt,
                    )
                else:
                    run.record_correction(now)
                    run.set_feedback(feedback, now)
                    if step_name == "test":
                        self._apply_transition(
                            uow,
                            run,
                            WorkflowState.IMPLEMENTING,
                            "TestsFailed",
                            now=now,
                            reason_code=error_code,
                            feedback=feedback,
                            result=result,
                            step_name=step_name,
                            attempt=original_attempt,
                        )
                    elif step_name == "review":
                        self._apply_transition(
                            uow,
                            run,
                            WorkflowState.IMPLEMENTING,
                            "ReviewChangesRequested",
                            now=now,
                            reason_code=error_code,
                            feedback=feedback,
                            result=result,
                            step_name=step_name,
                            attempt=original_attempt,
                        )
                    elif step_name == "create_pr" and error_code in (
                        "PR_APPROVAL_STALE",
                        "PR_APPROVAL_REQUIRED",
                    ):
                        self._apply_transition(
                            uow,
                            run,
                            WorkflowState.IMPLEMENTING,
                            "PRApprovalInvalidated",
                            now=now,
                            reason_code=error_code,
                            feedback=feedback,
                            result=result,
                            step_name=step_name,
                            attempt=original_attempt,
                        )
                    elif step_name in ("analyze", "specify", "architect", "plan"):
                        self._schedule_correction_retry(
                            uow,
                            run,
                            now,
                            step_name=step_name,
                            attempt=original_attempt,
                            error_code=error_code,
                            feedback=feedback,
                            result=result,
                        )
                    else:
                        self._apply_transition(
                            uow,
                            run,
                            WorkflowState.ESCALATED,
                            "CorrectionExhausted",
                            now=now,
                            reason_code="CORRECTION_NOT_SUPPORTED",
                            feedback=feedback,
                            result=result,
                            fallback_failed=True,
                            step_name=step_name,
                            attempt=original_attempt,
                        )
                self._confirm_fence(uow, step_id, lease_epoch)
                uow.commit()
                self._metrics.increment("workflow_step_corrections_total")
                self._logger.warning(
                    "workflow_step_needs_correction",
                    workflow_run_id=str(run_id),
                    step_id=str(step_id),
                    step_name=step_name,
                    attempt=original_attempt,
                    error_code=error_code,
                    correlation_id=run.correlation_id,
                )
                return

            if result.outcome in (StepExecutorOutcome.NEEDS_CLARIFICATION, StepExecutorOutcome.REFUSED):
                error_code = result.error_code or result.outcome.value
                run.fail_step(
                    step_ref,
                    self._worker_id,
                    lease_epoch,
                    error_code,
                    now,
                    retryable=False,
                    next_attempt_at=None,
                )
                self._emit_attempt_recorded(
                    uow,
                    run,
                    now,
                    step_id=step_id,
                    step_name=step_name,
                    attempt=original_attempt,
                    outcome=result.outcome.value,
                    error_code=error_code,
                    result=result,
                )
                feedback = {
                    "source": result.outcome.value.lower(),
                    "error_code": error_code,
                    "message": result.feedback or result.error_message or error_code,
                }
                self._apply_transition(
                    uow,
                    run,
                    WorkflowState.ESCALATED,
                    result.outcome.value,
                    now=now,
                    reason_code=error_code,
                    feedback=feedback,
                    result=result,
                    fallback_failed=True,
                    step_name=step_name,
                    attempt=original_attempt,
                )
                self._confirm_fence(uow, step_id, lease_epoch)
                uow.commit()
                self._metrics.increment("workflow_steps_escalated_total")
                self._logger.warning(
                    "workflow_step_escalated",
                    workflow_run_id=str(run_id),
                    step_id=str(step_id),
                    step_name=step_name,
                    attempt=original_attempt,
                    outcome=result.outcome.value,
                    correlation_id=run.correlation_id,
                )
                return

            if result.outcome is StepExecutorOutcome.TRANSIENT_ERROR:
                retryable = step.attempt < step.max_attempts
                next_at: datetime | None = None
                if retryable:
                    delay = self._delay_for(run, step_id, original_attempt)
                    next_at = now + timedelta(seconds=delay)
                error_code = result.error_code or "TRANSIENT_ERROR"
                retried = run.fail_step(
                    step_ref,
                    self._worker_id,
                    lease_epoch,
                    error_code,
                    now,
                    retryable=retryable,
                    next_attempt_at=next_at,
                )
                if retried:
                    self._metrics.increment("workflow_step_retries_total")
                    step_after = run.find_step(step_ref)
                    uow.save_workflow(run, created=False)
                    self._emit_attempt_recorded(
                        uow,
                        run,
                        now,
                        step_id=step_id,
                        step_name=step_after.step_name.value,
                        attempt=original_attempt,
                        outcome="RETRY_SCHEDULED",
                        error_code=error_code,
                        next_attempt_at=step_after.next_attempt_at,
                        result=result,
                    )
                    self._confirm_fence(uow, step_id, lease_epoch)
                    uow.commit()
                    self._logger.warning(
                        "workflow_step_retry_scheduled",
                        workflow_run_id=str(run_id),
                        step_id=str(step_id),
                        step_name=step_after.step_name.value,
                        attempt=original_attempt,
                        error_code=error_code,
                        correlation_id=run.correlation_id,
                    )
                    return
                uow.save_workflow(run, created=False)
                self._emit_attempt_recorded(
                    uow,
                    run,
                    now,
                    step_id=step_id,
                    step_name=step_name,
                    attempt=original_attempt,
                    outcome="FAILED",
                    error_code=error_code,
                    result=result,
                )
                self._escalate_on_exhaustion(uow, run, now, reason_code="STEP_RETRIES_EXHAUSTED")
                self._confirm_fence(uow, step_id, lease_epoch)
                uow.commit()
                self._metrics.increment("workflow_steps_failed_total")
                self._metrics.increment("workflows_escalated_total")
                self._logger.warning(
                    "workflow_step_retries_exhausted",
                    workflow_run_id=str(run_id),
                    step_id=str(step_id),
                    step_name=step_name,
                    attempt=original_attempt,
                    error_code=error_code,
                    correlation_id=run.correlation_id,
                )
                return

            # PERMANENT_ERROR / CANCELLED : échec définitif
            error_code = result.error_code or result.outcome.value
            run.fail_step(
                step_ref,
                self._worker_id,
                lease_epoch,
                error_code,
                now,
                retryable=False,
                next_attempt_at=None,
            )
            uow.save_workflow(run, created=False)
            self._emit_attempt_recorded(
                uow,
                run,
                now,
                step_id=step_id,
                step_name=step_name,
                attempt=original_attempt,
                outcome="FAILED",
                error_code=error_code,
                result=result,
            )
            self._fail_workflow_on_permanent_step_error(uow, run, now, error_code)
            self._confirm_fence(uow, step_id, lease_epoch)
            uow.commit()
            self._metrics.increment("workflow_steps_failed_total")
            self._logger.error(
                "workflow_step_failed_permanently",
                workflow_run_id=str(run_id),
                step_id=str(step_id),
                step_name=step_name,
                attempt=original_attempt,
                error_code=error_code,
                correlation_id=run.correlation_id,
            )
        except StepLeaseLostError:
            uow.rollback()
            self._metrics.increment("workflow_step_lease_lost_total")
            self._logger.warning(
                "workflow_step_fence_rejected",
                workflow_run_id=str(run_id),
                step_id=str(step_id),
                lease_epoch=lease_epoch,
                lease_owner=self._worker_id,
            )
        except Exception:
            uow.rollback()
            raise

    def _success_transition(
        self, run: WorkflowRun, step_name: str, result: StepExecutionResult
    ) -> tuple[WorkflowState, str, str] | None:
        del step_name
        del result
        if run.state is WorkflowState.IMPLEMENTING:
            return (WorkflowState.TESTING, "CodeChangeProduced", "code_change_produced")
        if run.state is WorkflowState.TESTING:
            return (WorkflowState.REVIEWING, "TestsExecuted", "tests_executed")
        if run.state is WorkflowState.REVIEWING:
            if self._workflow_config.pr_gate_enabled:
                return (WorkflowState.AWAITING_PR_APPROVAL, "ReviewCompleted", "review_passed")
            return (WorkflowState.CREATING_PR, "ReviewCompleted", "review_passed_pr_gate_disabled")
        if run.state is WorkflowState.CREATING_PR:
            return (WorkflowState.COMPLETED, "PullRequestCreated", "pull_request_created")
        return None

    def _request_pr_gate_approval(
        self,
        run: WorkflowRun,
        *,
        step_id: UUID,
        now: datetime,
        result: StepExecutionResult | None = None,
    ) -> None:
        if self._approval_port is None:
            return
        pr_proposal: dict[str, Any] | None = None
        proposal_hash: str | None = None
        if result is not None and isinstance(result.details, dict):
            raw_proposal = result.details.get("pr_proposal")
            if isinstance(raw_proposal, dict):
                pr_proposal = dict(raw_proposal)
                raw_hash = raw_proposal.get("proposal_hash")
                if isinstance(raw_hash, str) and raw_hash:
                    proposal_hash = raw_hash
        idempotency_key = (
            f"approval-gate:{run.id.value}:PR:review:{proposal_hash}"
            if proposal_hash is not None
            else f"approval-gate:{run.id.value}:PR:review:{step_id}"
        )
        request = ApprovalGateRequest(
            workflow_run_id=run.id.value,
            workflow_step_id=step_id,
            step_name="review",
            gate_type="PR",
            scope_id=run.scope_id,
            correlation_id=run.correlation_id,
            idempotency_key=idempotency_key,
            pr_proposal=pr_proposal,
        )
        try:
            handle = self._approval_port.request_approval(request)
        except ApprovalPortUnavailableError as exc:
            raise RuntimeError("approval service unavailable") from exc
        except ApprovalPortRejectedError as exc:
            raise RuntimeError("approval request rejected") from exc
        del now
        self._metrics.increment("workflow_approval_requests_total")
        self._logger.info(
            "workflow_approval_requested",
            workflow_run_id=str(run.id.value),
            gate_type="PR",
            request_id=handle.request_id,
            correlation_id=run.correlation_id,
        )

    def _mvp_chain_complete(self, scope_id: UUID) -> bool:
        if self._sdd is None:
            return True
        snapshots = self._sdd.list_artifacts(scope_id)
        validated: set[str] = set()
        approved: set[str] = set()
        for snapshot in snapshots:
            if snapshot.freshness != "FRESH":
                continue
            if snapshot.status in ("VALIDATED", "APPROVED"):
                validated.add(snapshot.artifact_type)
            if snapshot.status == "APPROVED":
                approved.add(snapshot.artifact_type)
        required_validated = {
            "PRD",
            "TECHNICAL_SPECIFICATION",
            "ARCHITECTURE_DOCUMENT",
            "TASK",
        }
        required_approved = {"FUNCTIONAL_SPECIFICATION", "IMPLEMENTATION_PLAN"}
        return required_validated <= validated and required_approved <= approved

    @staticmethod
    def _correction_feedback(step_name: str, error_code: str, result: StepExecutionResult) -> dict[str, Any]:
        return {
            "source": "step_correction",
            "step_name": step_name,
            "error_code": error_code,
            "message": result.feedback or result.error_message or error_code,
            "details": result.details or {},
        }

    @staticmethod
    def _result_details(result: StepExecutionResult) -> dict[str, Any]:
        return {
            "outcome": result.outcome.value,
            "error_code": result.error_code,
            "error_message": result.error_message,
            "executor_ref": result.executor_ref,
            "feedback": result.feedback,
            "artifacts": [
                {
                    "artifact_id": str(item.artifact_id),
                    "artifact_type": item.artifact_type,
                    "version_id": str(item.version_id),
                    "version": item.version,
                    "content_hash": item.content_hash,
                    "schema_version": item.schema_version,
                    "status": item.status,
                }
                for item in result.artifacts
            ],
            "external_references": [
                {
                    "external_reference_id": str(item.external_reference_id),
                    "kind": item.kind,
                    "external_id": item.external_id,
                    "external_version": item.external_version,
                    "content_hash": item.content_hash,
                    "source_context": item.source_context,
                }
                for item in result.external_references
            ],
            "details": result.details or {},
        }

    def _apply_transition(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        to_state: WorkflowState,
        trigger: str,
        *,
        now: datetime,
        reason_code: str | None = None,
        feedback: dict[str, Any] | None = None,
        result: StepExecutionResult | None = None,
        clear_feedback: bool = False,
        fallback_failed: bool = False,
        step_name: str | None = None,
        attempt: int | None = None,
        actor_id: str = "workflow_step_worker",
    ) -> WorkflowStep | None:
        from_state = run.state
        target = to_state
        with self._tracer.start_span(
            "workflow.transition",
            span_attributes(
                workflow_run_id=str(run.id.value),
                correlation_id=run.correlation_id,
                from_state=from_state.value,
                to_state=to_state.value,
                trigger=trigger,
                reason_code=reason_code,
            ),
        ) as span:
            try:
                run.transition(target, trigger, now, reason_code=reason_code)
            except InvalidTransitionError:
                if not fallback_failed:
                    raise
                try:
                    target = WorkflowState.FAILED
                    run.transition(target, trigger, now, reason_code=reason_code)
                except InvalidTransitionError:
                    target = WorkflowState.ESCALATED
                    run.transition(target, trigger, now, reason_code=reason_code)
            if feedback is not None:
                run.set_feedback(feedback, now)
            elif clear_feedback:
                run.set_feedback(None, now)
            for active in run.steps:
                if active.is_active:
                    active.cancel(now)
            step = run.schedule_active_step(now) if target in DEFAULT_ACTIVE_STEP_BY_STATE else None
            uow.save_workflow(run, created=False)
            details: dict[str, Any] = {"trigger": trigger}
            if result is not None:
                details["result"] = self._result_details(result)
            if feedback is not None:
                details["feedback"] = feedback
            if step_name is not None:
                details["step_name"] = step_name
            if attempt is not None:
                details["attempt"] = attempt
            uow.append_transition(
                WorkflowTransitionRecord(
                    workflow_run_id=run.id.value,
                    occurred_at=now,
                    trigger=trigger,
                    from_state=from_state.value,
                    to_state=target.value,
                    actor_id=actor_id,
                    correlation_id=run.correlation_id,
                    reason_code=reason_code,
                    details=details,
                )
            )
            if target in SUSPENDED_STATES:
                self._emit_simple(
                    uow,
                    run,
                    "WorkflowSuspended",
                    now,
                    {
                        "previous_state": from_state.value,
                        "state": target.value,
                        "reason_code": reason_code,
                    },
                )
            elif from_state in SUSPENDED_STATES:
                self._emit_simple(
                    uow,
                    run,
                    "WorkflowResumed",
                    now,
                    {
                        "previous_state": from_state.value,
                        "state": target.value,
                        "reason_code": reason_code,
                    },
                )
            if target is WorkflowState.ESCALATED:
                self._emit_simple(
                    uow,
                    run,
                    "WorkflowEscalated",
                    now,
                    {"previous_state": from_state.value, "state": target.value, "reason_code": reason_code},
                )
            elif target is WorkflowState.COMPLETED:
                self._emit_simple(
                    uow,
                    run,
                    "WorkflowCompleted",
                    now,
                    {"previous_state": from_state.value, "state": target.value, "reason_code": reason_code},
                )
            elif target is WorkflowState.FAILED:
                self._emit_simple(
                    uow,
                    run,
                    "WorkflowFailed",
                    now,
                    {"previous_state": from_state.value, "state": target.value, "reason_code": reason_code},
                )
            elif target is WorkflowState.CANCELLED:
                self._emit_simple(
                    uow,
                    run,
                    "WorkflowCancelled",
                    now,
                    {"previous_state": from_state.value, "state": target.value, "reason_code": reason_code},
                )
            if step is not None:
                self._emit_simple(
                    uow,
                    run,
                    "StepScheduled",
                    now,
                    {
                        "step_id": str(step.id.value),
                        "step_name": step.step_name.value,
                        "attempt": step.attempt,
                        "previous_state": from_state.value,
                        "state": target.value,
                    },
                )
            self._metrics.increment("workflow_transitions_total")
            self._logger.info(
                "workflow_transition",
                workflow_run_id=str(run.id.value),
                from_state=from_state.value,
                to_state=target.value,
                trigger=trigger,
                correlation_id=run.correlation_id,
            )
            span.set_attribute("to_state", target.value)
            span.set_attribute("outcome", "applied")
        return step

    def _schedule_correction_retry(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        now: datetime,
        *,
        step_name: str,
        attempt: int,
        error_code: str,
        feedback: dict[str, Any],
        result: StepExecutionResult,
    ) -> None:
        state = run.state
        step = run.schedule_active_step(now)
        uow.save_workflow(run, created=False)
        uow.append_transition(
            WorkflowTransitionRecord(
                workflow_run_id=run.id.value,
                occurred_at=now,
                trigger="CorrectionScheduled",
                from_state=state.value,
                to_state=state.value,
                actor_id="workflow_step_worker",
                correlation_id=run.correlation_id,
                reason_code=error_code,
                details={
                    "trigger": "CorrectionScheduled",
                    "step_name": step_name,
                    "attempt": attempt,
                    "feedback": feedback,
                    "result": self._result_details(result),
                },
            )
        )
        if step is not None:
            self._emit_simple(
                uow,
                run,
                "StepScheduled",
                now,
                {
                    "step_id": str(step.id.value),
                    "step_name": step.step_name.value,
                    "attempt": step.attempt,
                    "previous_state": state.value,
                    "state": state.value,
                },
            )
        self._metrics.increment("workflow_transitions_total")

    def _confirm_fence(self, uow: WorkflowUnitOfWork, step_id: UUID, lease_epoch: int) -> None:
        if not uow.confirm_step_fence(step_id, self._worker_id, lease_epoch):
            raise StepLeaseLostError("step lease was lost before commit")

    def _escalate_on_exhaustion(
        self, uow: WorkflowUnitOfWork, run: WorkflowRun, now: datetime, *, reason_code: str
    ) -> None:
        from_state = run.state
        target: WorkflowState
        event_type: str
        with self._tracer.start_span(
            "workflow.transition",
            span_attributes(
                workflow_run_id=str(run.id.value),
                correlation_id=run.correlation_id,
                from_state=from_state.value,
                trigger="StepFailed",
                reason_code=reason_code,
            ),
        ) as span:
            try:
                run.transition(WorkflowState.ESCALATED, "StepFailed", now, reason_code=reason_code)
                target = WorkflowState.ESCALATED
                event_type = "WorkflowEscalated"
            except InvalidTransitionError:
                run.transition(WorkflowState.FAILED, "StepFailed", now, reason_code=reason_code)
                target = WorkflowState.FAILED
                event_type = "WorkflowFailed"
            uow.save_workflow(run, created=False)
            self._append_workflow_transition(
                uow, run, from_state, "StepFailed", "workflow_step_worker", now, reason_code=reason_code
            )
            self._emit_simple(
                uow,
                run,
                event_type,
                now,
                {"previous_state": from_state.value, "state": target.value, "reason_code": reason_code},
            )
            span.set_attribute("to_state", target.value)
            span.set_attribute("outcome", "applied")

    def _fail_workflow_on_permanent_step_error(
        self, uow: WorkflowUnitOfWork, run: WorkflowRun, now: datetime, error_code: str
    ) -> None:
        from_state = run.state
        if is_terminal(from_state) or run.state is WorkflowState.ESCALATED:
            return
        with self._tracer.start_span(
            "workflow.transition",
            span_attributes(
                workflow_run_id=str(run.id.value),
                correlation_id=run.correlation_id,
                from_state=from_state.value,
                trigger="StepFailed",
                reason_code=error_code,
            ),
        ) as span:
            try:
                run.transition(WorkflowState.FAILED, "StepFailed", now, reason_code=error_code)
                target = WorkflowState.FAILED
                event_type = "WorkflowFailed"
            except InvalidTransitionError:
                run.transition(WorkflowState.ESCALATED, "StepFailed", now, reason_code=error_code)
                target = WorkflowState.ESCALATED
                event_type = "WorkflowEscalated"
            uow.save_workflow(run, created=False)
            self._append_workflow_transition(
                uow, run, from_state, "StepFailed", "workflow_step_worker", now, reason_code=error_code
            )
            self._emit_simple(
                uow,
                run,
                event_type,
                now,
                {"previous_state": from_state.value, "state": target.value, "reason_code": error_code},
            )
            span.set_attribute("to_state", target.value)
            span.set_attribute("outcome", "applied")

    @staticmethod
    def _duration_exceeded(run: WorkflowRun, now: datetime) -> bool:
        max_duration = run.limits.max_duration_seconds
        if max_duration is None or is_terminal(run.state) or run.state is WorkflowState.ESCALATED:
            return False
        return (now - run.created_at).total_seconds() > max_duration

    def _escalate_duration(self, uow: WorkflowUnitOfWork, run: WorkflowRun, now: datetime) -> None:
        from_state = run.state
        reason_code = "MAX_DURATION_EXCEEDED"
        with self._tracer.start_span(
            "workflow.transition",
            span_attributes(
                workflow_run_id=str(run.id.value),
                correlation_id=run.correlation_id,
                from_state=from_state.value,
                trigger="MaxDurationExceeded",
                reason_code=reason_code,
            ),
        ) as span:
            try:
                run.transition(WorkflowState.ESCALATED, "MaxDurationExceeded", now, reason_code=reason_code)
                event_type = "WorkflowEscalated"
            except InvalidTransitionError:
                run.transition(WorkflowState.FAILED, "MaxDurationExceeded", now, reason_code=reason_code)
                event_type = "WorkflowFailed"
            for step in run.steps:
                if step.is_active:
                    step.cancel(now)
            uow.save_workflow(run, created=False)
            self._append_workflow_transition(
                uow,
                run,
                from_state,
                "MaxDurationExceeded",
                "workflow_orchestrator",
                now,
                reason_code=reason_code,
            )
            self._emit_simple(
                uow,
                run,
                event_type,
                now,
                {"previous_state": from_state.value, "state": run.state.value, "reason_code": reason_code},
            )
            span.set_attribute("to_state", run.state.value)
            span.set_attribute("outcome", "applied")
        self._metrics.increment("workflows_duration_exceeded_total")
        self._logger.warning(
            "workflow_duration_limit_exceeded",
            workflow_run_id=str(run.id.value),
            previous_state=from_state.value,
            state=run.state.value,
        )

    def enforce_expired_durations(self, *, now: datetime | None = None) -> int:
        at = now if now is not None else self._clock.now()
        candidates: list[UUID] = []
        read_uow = self._uow_factory.create()
        read_uow.begin()
        try:
            for run in read_uow.list_active_workflows():
                if self._duration_exceeded(run, at):
                    candidates.append(run.id.value)
        finally:
            read_uow.rollback()
        enforced = 0
        for workflow_id in candidates:
            uow = self._uow_factory.create()
            uow.begin()
            try:
                locked_run = uow.get_workflow(workflow_id, for_update=True)
                if locked_run is None or not self._duration_exceeded(locked_run, at):
                    uow.rollback()
                    continue
                self._escalate_duration(uow, locked_run, at)
                uow.commit()
                enforced += 1
            except Exception:
                uow.rollback()
                raise
        return enforced

    # -------------------------------------------------------------- heartbeat

    def heartbeat_step(self, step_id: UUID, lease_epoch: int) -> bool:
        uow = self._uow_factory.create()
        uow.begin()
        now = self._clock.now()
        try:
            row = uow.find_step_run_id(step_id)
            if row is None:
                uow.rollback()
                return False
            run = uow.get_workflow(row, for_update=True)
            if run is None:
                uow.rollback()
                return False
            changed = run.heartbeat_step(
                WorkflowStepId(step_id), self._worker_id, lease_epoch, now, self._config.lease_ttl_seconds
            )
            if changed:
                uow.save_workflow(run, created=False)
                uow.commit()
                return True
            uow.rollback()
            return False
        except Exception:
            uow.rollback()
            raise

    def _start_heartbeat(self, step_id: UUID, lease_epoch: int) -> Callable[[], None]:
        stop_event = threading.Event()
        interval = self._config.heartbeat_interval_seconds

        def loop() -> None:
            while not stop_event.wait(interval):
                try:
                    if not self.heartbeat_step(step_id, lease_epoch):
                        self._logger.warning(
                            "workflow_step_heartbeat_rejected",
                            step_id=str(step_id),
                            lease_epoch=lease_epoch,
                            lease_owner=self._worker_id,
                        )
                        return
                except Exception as exc:
                    self._logger.warning(
                        "workflow_step_heartbeat_error",
                        step_id=str(step_id),
                        lease_epoch=lease_epoch,
                        error_type=type(exc).__name__,
                    )

        thread = threading.Thread(target=loop, name=f"workflow-heartbeat-{step_id}", daemon=True)
        thread.start()

        def stop() -> None:
            stop_event.set()
            thread.join(timeout=1.0)

        return stop

    # -------------------------------------------------------------- recovery

    def recover_expired_steps(self, *, now: datetime | None = None, limit: int = 100) -> int:
        recovered = 0
        seen: set[UUID] = set()
        for _ in range(limit):
            uow = self._uow_factory.create()
            uow.begin()
            at = now if now is not None else self._clock.now()
            try:
                found = uow.find_expired_step(at)
                if found is None:
                    uow.rollback()
                    break
                run_id, step_id = found
                if step_id in seen:
                    uow.rollback()
                    break
                seen.add(step_id)
                run = uow.get_workflow(run_id, for_update=True)
                if run is None:
                    uow.rollback()
                    continue
                if not uow.lock_step(step_id, skip_locked=True):
                    uow.rollback()
                    continue
                try:
                    step = run.find_step(WorkflowStepId(step_id))
                except WorkflowNotFoundError:
                    uow.rollback()
                    continue
                if (
                    step.state is not StepState.LEASED
                    or step.lease_owner is None
                    or step.lease_expires_at is None
                    or step.lease_expires_at >= at
                ):
                    uow.rollback()
                    continue
                original_attempt = step.attempt
                lease_owner = step.lease_owner
                lease_epoch = step.lease_epoch
                retryable = step.attempt < step.max_attempts
                next_at: datetime | None = None
                if retryable:
                    next_at = at + timedelta(seconds=self._delay_for(run, step_id, original_attempt))
                retried = run.fail_step(
                    WorkflowStepId(step_id),
                    lease_owner,
                    lease_epoch,
                    "LEASE_EXPIRED",
                    at,
                    retryable=retryable,
                    next_attempt_at=next_at,
                )
                uow.save_workflow(run, created=False)
                self._emit_attempt_recorded(
                    uow,
                    run,
                    at,
                    step_id=step_id,
                    step_name=step.step_name.value,
                    attempt=original_attempt,
                    outcome="LEASE_EXPIRED",
                    error_code="LEASE_EXPIRED",
                    next_attempt_at=run.find_step(WorkflowStepId(step_id)).next_attempt_at,
                )
                if not retried:
                    self._escalate_on_exhaustion(uow, run, at, reason_code="STEP_LEASE_EXPIRED_RETRIES_EXHAUSTED")
                uow.commit()
                recovered += 1
                self._metrics.increment("workflow_step_leases_recovered_total")
                self._logger.warning(
                    "workflow_step_lease_recovered",
                    workflow_run_id=str(run_id),
                    step_id=str(step_id),
                    step_name=step.step_name.value,
                    attempt=original_attempt,
                    retried=retried,
                )
            except Exception:
                uow.rollback()
                raise
        return recovered

    def reconcile_blocked_workflows(
        self, *, now: datetime | None = None, stalled_after_seconds: int = 300
    ) -> list[UUID]:
        at = now if now is not None else self._clock.now()
        self.enforce_expired_durations(now=at)
        threshold = at - timedelta(seconds=stalled_after_seconds)
        blocked: list[UUID] = []
        uow = self._uow_factory.create()
        uow.begin()
        try:
            for run in uow.list_active_workflows():
                if run.state in _WORKFLOW_BLOCKING_WAIT_STATES or run.state in SUSPENDED_STATES:
                    continue
                active = run.active_step()
                reason: str | None = None
                if active is None:
                    if self._awaiting_external_event(run):
                        continue
                    reason = "missing_active_step"
                elif active.state is StepState.PENDING:
                    due = active.next_attempt_at or active.created_at
                    if due <= threshold:
                        reason = "pending_step_overdue"
                elif active.state is StepState.LEASED:
                    if active.lease_expires_at is not None and active.lease_expires_at <= at:
                        reason = "leased_step_expired"
                if reason is not None:
                    blocked.append(run.id.value)
                    self._logger.warning(
                        "workflow_blocked_detected",
                        workflow_run_id=str(run.id.value),
                        state=run.state.value,
                        reason=reason,
                        correlation_id=run.correlation_id,
                    )
            uow.rollback()
        except Exception:
            uow.rollback()
            raise
        if blocked:
            self._metrics.set_gauge("workflows_blocked", float(len(blocked)))
        return blocked

    # -------------------------------------------------------------- helpers

    @staticmethod
    def _awaiting_external_event(run: WorkflowRun) -> bool:
        step_name = DEFAULT_ACTIVE_STEP_BY_STATE.get(run.state)
        if step_name is None:
            return False
        matching = [step for step in run.steps if step.step_name.value == step_name]
        if not matching:
            return False
        latest = max(matching, key=lambda step: (step.created_at, step.attempt, str(step.id.value)))
        return latest.state is StepState.SUCCEEDED

    def _delay_for(self, run: WorkflowRun, step_id: UUID, attempt_number: int) -> float:
        rng = random.Random(f"{run.id.value}:{step_id}:{attempt_number}")
        return self._config.retry_policy.delay_seconds(attempt_number, rng)

    def _append_workflow_transition(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        from_state: WorkflowState,
        trigger: str,
        actor_id: str,
        now: datetime,
        *,
        reason_code: str | None = None,
    ) -> None:
        uow.append_transition(
            WorkflowTransitionRecord(
                workflow_run_id=run.id.value,
                occurred_at=now,
                trigger=trigger,
                from_state=from_state.value,
                to_state=run.state.value,
                actor_id=actor_id,
                correlation_id=run.correlation_id,
                reason_code=reason_code,
                details={"trigger": trigger},
            )
        )

    def _emit_attempt_recorded(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        now: datetime,
        *,
        step_id: UUID,
        step_name: str,
        attempt: int,
        outcome: str,
        error_code: str | None = None,
        executor_ref: str | None = None,
        next_attempt_at: datetime | None = None,
        result: StepExecutionResult | None = None,
    ) -> None:
        extra: dict[str, object] = {
            "step_id": str(step_id),
            "step_name": step_name,
            "attempt": attempt,
            "outcome": outcome,
        }
        if error_code is not None:
            extra["error_code"] = error_code
        if executor_ref is not None:
            extra["executor_ref"] = executor_ref
        if next_attempt_at is not None:
            extra["next_attempt_at"] = next_attempt_at.isoformat()
        if result is not None:
            extra["result"] = self._result_details(result)
        self._emit_simple(uow, run, "StepAttemptRecorded", now, extra)

    def _emit_simple(
        self,
        uow: WorkflowUnitOfWork,
        run: WorkflowRun,
        event_type: str,
        now: datetime,
        extra: dict[str, object],
    ) -> None:
        payload: dict[str, object] = {
            "workflow_run_id": str(run.id.value),
            "scope_id": str(run.scope_id),
            "state": run.state.value,
            "correlation_id": run.correlation_id,
        }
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
