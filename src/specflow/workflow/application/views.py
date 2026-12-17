from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from ..domain.model import StepAttempt, WorkflowRun, WorkflowStep


class _ViewModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class StepAttemptView(_ViewModel):
    id: UUID
    attempt_number: int
    status: str
    lease_owner: str | None
    lease_epoch: int
    lease_expires_at: datetime | None
    next_attempt_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    last_error_code: str | None


class WorkflowStepView(_ViewModel):
    id: UUID
    step_name: str
    state: str
    attempt: int
    max_attempts: int
    idempotency_key: str
    lease_owner: str | None
    lease_epoch: int
    lease_expires_at: datetime | None
    next_attempt_at: datetime | None
    last_error_code: str | None
    started_at: datetime | None
    finished_at: datetime | None
    attempts: list[StepAttemptView]


class WorkflowRunView(_ViewModel):
    id: UUID
    repository_id: int
    issue_number: int
    scope_id: UUID
    state: str
    cycle: int
    revision: int
    iteration_counts: dict[str, int]
    feedback: dict[str, object] | None
    correlation_id: str
    request_event_id: UUID
    request_idempotency_key: str
    previous_workflow_run_id: UUID | None
    terminal_reason: str | None
    escalation_reason: str | None
    created_at: datetime
    updated_at: datetime
    suspended_at: datetime | None
    terminal_at: datetime | None
    steps: list[WorkflowStepView]


def attempt_to_view(attempt: StepAttempt) -> StepAttemptView:
    return StepAttemptView(
        id=attempt.id.value,
        attempt_number=attempt.attempt_number,
        status=attempt.status.value,
        lease_owner=attempt.lease_owner,
        lease_epoch=attempt.lease_epoch,
        lease_expires_at=attempt.lease_expires_at,
        next_attempt_at=attempt.next_attempt_at,
        started_at=attempt.started_at,
        finished_at=attempt.finished_at,
        last_error_code=attempt.last_error_code,
    )


def step_to_view(step: WorkflowStep) -> WorkflowStepView:
    return WorkflowStepView(
        id=step.id.value,
        step_name=step.step_name.value,
        state=step.state.value,
        attempt=step.attempt,
        max_attempts=step.max_attempts,
        idempotency_key=step.idempotency_key,
        lease_owner=step.lease_owner,
        lease_epoch=step.lease_epoch,
        lease_expires_at=step.lease_expires_at,
        next_attempt_at=step.next_attempt_at,
        last_error_code=step.last_error_code,
        started_at=step.started_at,
        finished_at=step.finished_at,
        attempts=[attempt_to_view(item) for item in step.attempts],
    )


def workflow_to_view(run: WorkflowRun) -> WorkflowRunView:
    return WorkflowRunView(
        id=run.id.value,
        repository_id=run.repository_id,
        issue_number=run.issue_number,
        scope_id=run.scope_id,
        state=run.state.value,
        cycle=run.cycle.value,
        revision=run.revision,
        iteration_counts=dict(run.iteration_counts),
        feedback=dict(run.feedback) if run.feedback is not None else None,
        correlation_id=run.correlation_id,
        request_event_id=run.request_event_id,
        request_idempotency_key=run.request_idempotency_key,
        previous_workflow_run_id=run.previous_workflow_run_id.value
        if run.previous_workflow_run_id is not None
        else None,
        terminal_reason=run.terminal_reason,
        escalation_reason=run.escalation_reason,
        created_at=run.created_at,
        updated_at=run.updated_at,
        suspended_at=run.suspended_at,
        terminal_at=run.terminal_at,
        steps=[step_to_view(step) for step in run.steps],
    )
