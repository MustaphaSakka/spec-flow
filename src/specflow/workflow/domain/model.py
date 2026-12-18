from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from .errors import InvalidTransitionError, InvalidValueError, StepLeaseLostError, WorkflowNotFoundError
from .state_machine import ensure_transition_allowed, is_terminal
from .value_objects import (
    DEFAULT_ACTIVE_STEP_BY_STATE,
    SUSPENDED_STATES,
    CycleNumber,
    LeaseOwner,
    StepAttemptId,
    StepName,
    StepState,
    WorkflowLimits,
    WorkflowRunId,
    WorkflowState,
    WorkflowStepId,
    ensure_aware,
)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,200}$")


def _require_id(value: str, field_name: str) -> str:
    if not isinstance(value, str) or _SAFE_ID_RE.fullmatch(value) is None:
        raise InvalidValueError(f"{field_name} must be a non-empty safe identifier")
    return value


@dataclass(slots=True)
class StepAttempt:
    id: StepAttemptId
    attempt_number: int
    status: StepState
    created_at: datetime
    updated_at: datetime
    lease_owner: str | None = None
    lease_epoch: int = 0
    lease_expires_at: datetime | None = None
    next_attempt_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_error_code: str | None = None

    def __post_init__(self) -> None:
        if self.attempt_number <= 0:
            raise InvalidValueError("attempt_number must be positive")
        ensure_aware(self.created_at, "created_at")
        ensure_aware(self.updated_at, "updated_at")


@dataclass(slots=True)
class WorkflowStep:
    id: WorkflowStepId
    workflow_run_id: WorkflowRunId
    step_name: StepName
    state: StepState
    attempt: int
    max_attempts: int
    created_at: datetime
    updated_at: datetime
    lease_owner: str | None = None
    lease_epoch: int = 0
    lease_expires_at: datetime | None = None
    next_attempt_at: datetime | None = None
    last_error_code: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    attempts: list[StepAttempt] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.attempt <= 0 or self.max_attempts <= 0:
            raise InvalidValueError("attempt and max_attempts must be positive")
        ensure_aware(self.created_at, "created_at")
        ensure_aware(self.updated_at, "updated_at")

    @classmethod
    def schedule(
        cls,
        *,
        workflow_run_id: WorkflowRunId,
        step_name: StepName,
        attempt: int,
        max_attempts: int,
        now: datetime,
    ) -> WorkflowStep:
        step_id = WorkflowStepId(uuid4())
        attempt_entity = StepAttempt(
            id=StepAttemptId(uuid4()),
            attempt_number=attempt,
            status=StepState.PENDING,
            created_at=now,
            updated_at=now,
            next_attempt_at=now,
        )
        return cls(
            id=step_id,
            workflow_run_id=workflow_run_id,
            step_name=step_name,
            state=StepState.PENDING,
            attempt=attempt,
            max_attempts=max_attempts,
            created_at=now,
            updated_at=now,
            next_attempt_at=now,
            attempts=[attempt_entity],
        )

    @property
    def idempotency_key(self) -> str:
        return f"{self.workflow_run_id.value}:{self.step_name.value}:{self.attempt}"

    @property
    def is_active(self) -> bool:
        return self.state in (StepState.PENDING, StepState.LEASED)

    def current_attempt(self) -> StepAttempt:
        for attempt in reversed(self.attempts):
            if attempt.attempt_number == self.attempt:
                return attempt
        raise WorkflowNotFoundError("current step attempt not found")

    def claim(self, worker_id: str, now: datetime, lease_ttl_seconds: int) -> None:
        ensure_aware(now, "now")
        if self.state is not StepState.PENDING:
            raise InvalidTransitionError("only a PENDING step can be claimed")
        if self.next_attempt_at is not None and self.next_attempt_at > now:
            raise InvalidTransitionError("step is not due for claim")
        lease_owner = LeaseOwner(worker_id).value
        self.state = StepState.LEASED
        self.lease_owner = lease_owner
        self.lease_epoch += 1
        self.lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
        self.started_at = self.started_at or now
        self.next_attempt_at = None
        self.updated_at = now
        attempt = self.current_attempt()
        attempt.status = StepState.LEASED
        attempt.lease_owner = lease_owner
        attempt.lease_epoch = self.lease_epoch
        attempt.lease_expires_at = self.lease_expires_at
        attempt.started_at = attempt.started_at or now
        attempt.updated_at = now

    def heartbeat(self, lease_owner: str, lease_epoch: int, now: datetime, lease_ttl_seconds: int) -> bool:
        ensure_aware(now, "now")
        if self.state is not StepState.LEASED or self.lease_owner != lease_owner or self.lease_epoch != lease_epoch:
            return False
        self.lease_expires_at = now + timedelta(seconds=lease_ttl_seconds)
        self.updated_at = now
        attempt = self.current_attempt()
        attempt.lease_expires_at = self.lease_expires_at
        attempt.updated_at = now
        return True

    def _ensure_fence(self, lease_owner: str, lease_epoch: int) -> None:
        if self.state is not StepState.LEASED or self.lease_owner != lease_owner or self.lease_epoch != lease_epoch:
            raise StepLeaseLostError("step lease is no longer owned by this worker/epoch")

    def complete(self, lease_owner: str, lease_epoch: int, now: datetime, executor_ref: str | None = None) -> None:
        ensure_aware(now, "now")
        self._ensure_fence(lease_owner, lease_epoch)
        self.state = StepState.SUCCEEDED
        self.finished_at = now
        self.lease_owner = None
        self.lease_expires_at = None
        self.next_attempt_at = None
        self.updated_at = now
        attempt = self.current_attempt()
        attempt.status = StepState.SUCCEEDED
        attempt.finished_at = now
        attempt.lease_expires_at = None
        attempt.updated_at = now
        _ = executor_ref

    def fail(
        self,
        lease_owner: str,
        lease_epoch: int,
        error_code: str,
        now: datetime,
        *,
        retryable: bool,
        next_attempt_at: datetime | None,
    ) -> bool:
        ensure_aware(now, "now")
        self._ensure_fence(lease_owner, lease_epoch)
        attempt = self.current_attempt()
        attempt.status = StepState.FAILED
        attempt.finished_at = now
        attempt.last_error_code = error_code
        attempt.lease_expires_at = None
        attempt.updated_at = now
        self.last_error_code = error_code
        self.lease_owner = None
        self.lease_expires_at = None
        self.updated_at = now
        if retryable and self.attempt < self.max_attempts and next_attempt_at is not None:
            self.attempt += 1
            self.state = StepState.PENDING
            self.next_attempt_at = next_attempt_at
            new_attempt = StepAttempt(
                id=StepAttemptId(uuid4()),
                attempt_number=self.attempt,
                status=StepState.PENDING,
                created_at=now,
                updated_at=now,
                next_attempt_at=next_attempt_at,
            )
            self.attempts.append(new_attempt)
            return True
        self.state = StepState.FAILED
        self.finished_at = now
        self.next_attempt_at = None
        return False

    def mark_succeeded_from_recovery(self, now: datetime) -> None:  # pragma: no cover - réservé usages futurs
        ensure_aware(now, "now")
        self.state = StepState.SUCCEEDED
        self.finished_at = now
        self.updated_at = now

    def cancel(self, now: datetime) -> None:
        ensure_aware(now, "now")
        if self.state in (StepState.SUCCEEDED, StepState.FAILED, StepState.CANCELLED):
            return
        if self.attempts:
            attempt = self.current_attempt()
            attempt.status = StepState.CANCELLED
            attempt.finished_at = now
            attempt.updated_at = now
        self.state = StepState.CANCELLED
        self.lease_owner = None
        self.lease_expires_at = None
        self.next_attempt_at = None
        self.finished_at = now
        self.updated_at = now

    def recover_expired_lease(self, now: datetime, *, next_attempt_at: datetime | None) -> bool:
        ensure_aware(now, "now")
        if self.state is not StepState.LEASED or self.lease_expires_at is None or self.lease_expires_at >= now:
            return False
        attempt = self.current_attempt()
        attempt.status = StepState.FAILED
        attempt.finished_at = now
        attempt.last_error_code = "LEASE_EXPIRED"
        attempt.lease_expires_at = None
        attempt.updated_at = now
        self.last_error_code = "LEASE_EXPIRED"
        self.lease_owner = None
        self.lease_expires_at = None
        self.updated_at = now
        if self.attempt < self.max_attempts and next_attempt_at is not None:
            self.attempt += 1
            self.state = StepState.PENDING
            self.next_attempt_at = next_attempt_at
            self.attempts.append(
                StepAttempt(
                    id=StepAttemptId(uuid4()),
                    attempt_number=self.attempt,
                    status=StepState.PENDING,
                    created_at=now,
                    updated_at=now,
                    next_attempt_at=next_attempt_at,
                )
            )
            return True
        self.state = StepState.FAILED
        self.finished_at = now
        self.next_attempt_at = None
        return True


@dataclass(slots=True)
class WorkflowRun:
    id: WorkflowRunId
    repository_id: int
    issue_number: int
    request_event_id: UUID
    request_idempotency_key: str
    scope_id: UUID
    state: WorkflowState
    cycle: CycleNumber
    correlation_id: str
    revision: int
    created_at: datetime
    updated_at: datetime
    source_intake_id: UUID | None = None
    source_delivery_id: str | None = None
    previous_workflow_run_id: WorkflowRunId | None = None
    policy_version: str | None = None
    risk_level: str | None = None
    iteration_counts: dict[str, int] = field(default_factory=dict)
    feedback: dict[str, Any] | None = None
    issue_context: dict[str, Any] | None = None
    limits: WorkflowLimits = field(default_factory=WorkflowLimits)
    terminal_reason: str | None = None
    escalation_reason: str | None = None
    suspended_at: datetime | None = None
    terminal_at: datetime | None = None
    steps: list[WorkflowStep] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.repository_id <= 0 or self.issue_number <= 0:
            raise InvalidValueError("repository_id and issue_number must be positive")
        _require_id(self.request_idempotency_key, "request_idempotency_key")
        _require_id(self.correlation_id, "correlation_id")
        ensure_aware(self.created_at, "created_at")
        ensure_aware(self.updated_at, "updated_at")
        if self.revision <= 0:
            raise InvalidValueError("revision must be positive")

    @classmethod
    def create_received(
        cls,
        *,
        workflow_run_id: WorkflowRunId,
        repository_id: int,
        issue_number: int,
        source_intake_id: UUID | None,
        source_delivery_id: str | None,
        request_event_id: UUID,
        request_idempotency_key: str,
        scope_id: UUID,
        correlation_id: str,
        cycle: CycleNumber,
        previous_workflow_run_id: WorkflowRunId | None,
        limits: WorkflowLimits,
        now: datetime,
        issue_context: dict[str, Any] | None = None,
    ) -> WorkflowRun:
        ensure_aware(now, "now")
        return cls(
            id=workflow_run_id,
            repository_id=repository_id,
            issue_number=issue_number,
            request_event_id=request_event_id,
            request_idempotency_key=request_idempotency_key,
            scope_id=scope_id,
            state=WorkflowState.RECEIVED,
            cycle=cycle,
            correlation_id=correlation_id,
            revision=1,
            created_at=now,
            updated_at=now,
            source_intake_id=source_intake_id,
            source_delivery_id=source_delivery_id,
            previous_workflow_run_id=previous_workflow_run_id,
            issue_context=issue_context,
            limits=limits,
            steps=[],
        )

    def record_correction(self, now: datetime) -> int:
        ensure_aware(now, "now")
        count = int(self.iteration_counts.get("correction", 0)) + 1
        self.iteration_counts["correction"] = count
        self.updated_at = now
        return count

    def set_feedback(self, feedback: dict[str, Any] | None, now: datetime) -> None:
        ensure_aware(now, "now")
        self.feedback = feedback
        self.updated_at = now

    def _bump(self, now: datetime) -> None:
        ensure_aware(now, "now")
        self.revision += 1
        self.updated_at = now

    def transition(
        self,
        to_state: WorkflowState,
        trigger: str,
        now: datetime,
        *,
        reason_code: str | None = None,
    ) -> None:
        ensure_aware(now, "now")
        if is_terminal(self.state):
            raise InvalidTransitionError(f"workflow in terminal state {self.state.value} cannot transition")
        ensure_transition_allowed(self.state, to_state)
        self.state = to_state
        self.updated_at = now
        if to_state in SUSPENDED_STATES:
            self.suspended_at = now
        else:
            self.suspended_at = None
        if to_state is WorkflowState.ESCALATED:
            self.escalation_reason = reason_code
        elif self.escalation_reason is not None and not is_terminal(to_state):
            self.escalation_reason = None
        if is_terminal(to_state):
            self.terminal_at = now
            self.terminal_reason = reason_code if reason_code is not None else trigger
        self.revision += 1

    def schedule_step(self, step_name: str, now: datetime) -> WorkflowStep:
        ensure_aware(now, "now")
        if is_terminal(self.state):
            raise InvalidTransitionError("cannot schedule a step on a terminal workflow")
        if any(step.is_active for step in self.steps):
            raise InvalidTransitionError("a workflow can have at most one active step")
        if self.limits.max_steps is not None and len(self.steps) >= self.limits.max_steps:
            raise InvalidTransitionError("maximum number of steps reached")
        parsed_name = StepName(step_name)
        existing_attempts = [
            attempt.attempt_number for step in self.steps if step.step_name == parsed_name for attempt in step.attempts
        ]
        attempt_number = max(existing_attempts, default=0) + 1
        step = WorkflowStep.schedule(
            workflow_run_id=self.id,
            step_name=parsed_name,
            attempt=attempt_number,
            max_attempts=self.limits.max_attempts_per_step,
            now=now,
        )
        self.steps.append(step)
        self._bump(now)
        return step

    def schedule_active_step(self, now: datetime) -> WorkflowStep | None:
        step_name = DEFAULT_ACTIVE_STEP_BY_STATE.get(self.state)
        if step_name is None:
            return None
        for step in self.steps:
            if step.step_name.value == step_name and step.is_active:
                return step
        return self.schedule_step(step_name, now)

    def find_step(self, step_id: WorkflowStepId) -> WorkflowStep:
        for step in self.steps:
            if step.id == step_id:
                return step
        raise WorkflowNotFoundError("workflow step not found")

    def active_step(self) -> WorkflowStep | None:
        for step in self.steps:
            if step.is_active:
                return step
        return None

    def cancel(self, now: datetime, reason: str) -> None:
        ensure_aware(now, "now")
        if is_terminal(self.state):
            raise InvalidTransitionError("workflow is already terminal")
        for step in self.steps:
            step.cancel(now)
        self.transition(WorkflowState.CANCELLED, "CancelWorkflow", now, reason_code=reason)

    def escalate(self, trigger: str, now: datetime, reason_code: str) -> None:
        ensure_aware(now, "now")
        ensure_transition_allowed(self.state, WorkflowState.ESCALATED)
        for step in self.steps:
            step.cancel(now)
        self.transition(WorkflowState.ESCALATED, trigger, now, reason_code=reason_code)

    def resume_from_escalation(self, target_state: WorkflowState, now: datetime) -> WorkflowStep | None:
        ensure_aware(now, "now")
        if self.state is not WorkflowState.ESCALATED:
            raise InvalidTransitionError("workflow is not escalated")
        if target_state not in (WorkflowState.PLANNING, WorkflowState.IMPLEMENTING):
            raise InvalidTransitionError("escalation can only resume to PLANNING or IMPLEMENTING")
        self.transition(target_state, "ResumeRequested", now)
        step = self.schedule_active_step(now)
        return step

    def claim_step(
        self,
        step_id: WorkflowStepId,
        worker_id: str,
        now: datetime,
        lease_ttl_seconds: int,
    ) -> WorkflowStep:
        step = self.find_step(step_id)
        step.claim(worker_id, now, lease_ttl_seconds)
        self._bump(now)
        return step

    def heartbeat_step(
        self,
        step_id: WorkflowStepId,
        lease_owner: str,
        lease_epoch: int,
        now: datetime,
        lease_ttl_seconds: int,
    ) -> bool:
        step = self.find_step(step_id)
        changed = step.heartbeat(lease_owner, lease_epoch, now, lease_ttl_seconds)
        if changed:
            self._bump(now)
        return changed

    def complete_step(
        self,
        step_id: WorkflowStepId,
        lease_owner: str,
        lease_epoch: int,
        now: datetime,
        executor_ref: str | None = None,
    ) -> None:
        step = self.find_step(step_id)
        step.complete(lease_owner, lease_epoch, now, executor_ref)
        self._bump(now)

    def fail_step(
        self,
        step_id: WorkflowStepId,
        lease_owner: str,
        lease_epoch: int,
        error_code: str,
        now: datetime,
        *,
        retryable: bool,
        next_attempt_at: datetime | None,
    ) -> bool:
        step = self.find_step(step_id)
        retried = step.fail(
            lease_owner,
            lease_epoch,
            error_code,
            now,
            retryable=retryable,
            next_attempt_at=next_attempt_at,
        )
        self._bump(now)
        return retried
