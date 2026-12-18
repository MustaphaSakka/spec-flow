from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class CallerModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["HUMAN", "SYSTEM", "AGENT"]
    role: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=128)


class CancelWorkflowCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: UUID
    reason: str = Field(min_length=1, max_length=500)
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1)


class RerunWorkflowCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    previous_workflow_id: UUID
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)


class ResumeEscalationCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: UUID
    target_state: Literal["PLANNING", "IMPLEMENTING"]
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1)


class AbandonWorkflowCommand(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: UUID
    reason: str = Field(min_length=1, max_length=500)
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=1)


class WorkflowCommandResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_id: UUID
    state: str
    revision: int
    cycle: int
    created: bool = False
    previous_workflow_run_id: UUID | None = None


class StepExecutorOutcome(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    NEEDS_CORRECTION = "NEEDS_CORRECTION"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    REFUSED = "REFUSED"
    TRANSIENT_ERROR = "TRANSIENT_ERROR"
    PERMANENT_ERROR = "PERMANENT_ERROR"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class ProducedArtifactRef:
    artifact_id: UUID
    artifact_type: str
    version_id: UUID
    version: int
    content_hash: str
    schema_version: int
    status: str


@dataclass(frozen=True, slots=True)
class ProducedExternalReference:
    external_reference_id: UUID
    kind: str
    external_id: str
    external_version: str
    content_hash: str
    source_context: str


@dataclass(frozen=True, slots=True)
class ArtifactSnapshot:
    artifact_id: UUID
    artifact_type: str
    version: int
    version_id: UUID
    content_hash: str
    schema_version: int
    status: str
    freshness: str
    approval_valid: bool
    usable: bool
    revision: int


@dataclass(frozen=True, slots=True)
class ValidationSnapshot:
    outcome: str
    promoted: bool
    report_id: UUID | None = None
    findings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class StepExecutionRequest:
    workflow_run_id: UUID
    step_id: UUID
    step_name: str
    attempt: int
    lease_epoch: int
    correlation_id: str
    scope_id: UUID
    repository_id: int = 0
    issue_number: int = 0
    workflow_state: str = ""
    feedback: dict[str, Any] | None = None
    iteration_counts: dict[str, int] | None = None
    issue_context: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class StepExecutionResult:
    outcome: StepExecutorOutcome
    error_code: str | None = None
    error_message: str | None = None
    executor_ref: str | None = None
    feedback: str | None = None
    artifacts: tuple[ProducedArtifactRef, ...] = ()
    external_references: tuple[ProducedExternalReference, ...] = ()
    details: dict[str, Any] | None = None


class ArtifactRefPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    artifact_id: UUID
    version: int = Field(gt=0)
    content_hash: str
    schema_version: int = Field(gt=0)


class ApprovalTargetPayload(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    type: Literal["ARTIFACT", "WORKFLOW_GATE"]
    artifact_ref: ArtifactRefPayload | None = None
    scope_id: UUID | None = None
    workflow_run_id: UUID | None = None
    gate_key: str | None = None
    context_hash: str | None = None


class ApprovalEventPayload(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    request_id: str = Field(min_length=1, max_length=128)
    target: ApprovalTargetPayload
    status: str | None = None
    approver_ref: str | None = None
    policy_version: str | None = None
    correlation_id: str | None = None
    causation_id: str | None = None
    reason: str | None = Field(default=None, max_length=500)


class RepositoryPayload(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    id: int = Field(gt=0)
    full_name: str | None = None
    default_branch: str | None = None
    installation_id: int | None = None


class IssuePayload(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    id: int | None = None
    number: int = Field(gt=0)
    title: str | None = Field(default=None, max_length=512)
    body: str | None = Field(default=None, max_length=100_000)
    labels: tuple[str, ...] = Field(default=(), max_length=50)
    html_url: str | None = Field(default=None, max_length=500)
    state: str | None = Field(default=None, max_length=32)


class WorkflowRequestedPayload(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")

    idempotency_key: str = Field(min_length=1, max_length=200)
    correlation_id: str = Field(min_length=1, max_length=128)
    intake_id: UUID | None = None
    delivery_id: str | None = None
    source: str | None = None
    repository: RepositoryPayload
    issue: IssuePayload


class ArtifactEventPayload(BaseModel):
    """Sous-ensemble des payloads M2 (snake_case) tolérant les champs supplémentaires."""

    model_config = ConfigDict(extra="ignore")

    artifact_ref: ArtifactRefPayload | None = None
    superseded_by: ArtifactRefPayload | None = None
    upstream_ref: ArtifactRefPayload | None = None
    replacement_ref: ArtifactRefPayload | None = None
    scope_id: UUID | None = None
    artifact_type: str | None = None
    artifact_id: UUID | None = None
    version_id: UUID | None = None
    approval_ref: str | None = None
    status: str | None = None
    outcome: str | None = None
    promoted: bool | None = None


@dataclass(frozen=True, slots=True)
class InboxMessageContract:
    """Vue minimale d'un message d'inbox utilisée par les handlers (définie côté contrat)."""

    message_id: UUID
    consumer_name: str
    envelope_version: str
    source_module: str
    event_id: UUID
    event_type: str
    schema_version: str
    occurred_at: datetime
    aggregate_type: str
    aggregate_id: UUID
    idempotency_key: str
    correlation_id: str
    causation_id: str | None
    payload: dict[str, Any]
    attempts: int
    max_attempts: int
    lease_owner: str | None
    lease_epoch: int


@dataclass(frozen=True, slots=True)
class WorkflowTransitionRecord:
    workflow_run_id: UUID
    occurred_at: datetime
    trigger: str
    from_state: str
    to_state: str
    actor_id: str
    correlation_id: str
    reason_code: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WorkflowOutboxEvent:
    id: UUID
    aggregate_type: str
    aggregate_id: UUID
    event_type: str
    schema_version: str
    payload: dict[str, Any]
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class StoredCommand:
    idempotency_key: str
    command_type: str
    actor_id: str
    payload_hash: str
    result: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CachedArtifactScope:
    artifact_id: UUID
    scope_id: UUID
    artifact_type: str
    resolved_at: datetime
