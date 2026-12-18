from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ..domain.value_objects import (
    ApprovalStatus,
    DecisionOutcome,
    GateType,
    TargetType,
)


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PullRequestProposalContract(_ContractModel):
    repository_full_name: str = Field(min_length=3, max_length=200)
    installation_id: int = Field(gt=0)
    source_branch: str = Field(min_length=1, max_length=200)
    base_branch: str = Field(min_length=1, max_length=200)
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    title: str = Field(min_length=1, max_length=256)
    body: str = Field(min_length=1, max_length=16384)
    issue_number: int = Field(gt=0)
    artifact_references: tuple[str, ...] = Field(min_length=1, max_length=200)
    task_references: tuple[str, ...] = Field(min_length=1, max_length=200)
    test_references: tuple[str, ...] = Field(min_length=1, max_length=200)
    evidence_references: tuple[str, ...] = Field(min_length=1, max_length=200)
    architecture_decisions: tuple[str, ...] = Field(default=(), max_length=100)


class CreateApprovalRequestCommand(_ContractModel):
    workflow_run_id: UUID
    workflow_step_id: UUID | None = None
    workflow_step_name: str = Field(min_length=1, max_length=64)
    gate_type: GateType
    scope_id: UUID | None = None
    artifact_id: UUID | None = None
    artifact_type: str | None = Field(default=None, max_length=64)
    artifact_version: int | None = Field(default=None, ge=1)
    artifact_version_id: UUID | None = None
    content_hash: str | None = Field(default=None, max_length=71)
    schema_version: int | None = Field(default=None, ge=1)
    correlation_id: str = Field(min_length=1, max_length=128)
    idempotency_key: str = Field(min_length=1, max_length=200)
    requested_by: str = Field(default="workflow_orchestrator", min_length=1, max_length=128)
    policy_version: str = Field(default="mvp-local@v1", min_length=1, max_length=64)
    proposal: PullRequestProposalContract | None = None
    proposal_hash: str | None = Field(default=None, max_length=71)


class DecideApprovalCommand(_ContractModel):
    request_id: UUID
    operator_id: str = Field(min_length=1, max_length=128)
    decision: DecisionOutcome
    comment: str | None = Field(default=None, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=128)


class ApprovalRequestView(_ContractModel):
    id: UUID
    workflow_run_id: UUID
    workflow_step_id: UUID | None
    workflow_step_name: str
    gate_type: GateType
    target_type: TargetType
    status: ApprovalStatus
    scope_id: UUID | None
    artifact_id: UUID | None
    artifact_type: str | None
    artifact_version: int | None
    artifact_version_id: UUID | None
    content_hash: str | None
    schema_version: int | None
    correlation_id: str
    requested_by: str
    policy_version: str
    idempotency_key: str
    created_at: datetime
    decided_at: datetime | None
    proposal: PullRequestProposalContract | None = None
    proposal_hash: str | None = None


class ApprovalDecisionView(_ContractModel):
    id: UUID
    request_id: UUID
    operator_id: str
    operator_roles: tuple[str, ...]
    decision: DecisionOutcome
    comment: str | None
    decided_at: datetime


class CreateApprovalResult(_ContractModel):
    request: ApprovalRequestView
    created: bool


class DecideApprovalResult(_ContractModel):
    request: ApprovalRequestView
    decision: ApprovalDecisionView
    created: bool


class PrApprovalStateView(_ContractModel):
    request_id: UUID
    workflow_run_id: UUID
    status: ApprovalStatus
    proposal: PullRequestProposalContract
    proposal_hash: str
    requested_by: str
    decided_by: str | None = None
    decided_at: datetime | None = None


class ApprovalRequestDetailView(_ContractModel):
    request: ApprovalRequestView
    decision: ApprovalDecisionView | None


class ApprovalDecisionContextView(_ContractModel):
    request: ApprovalRequestView
    decision: ApprovalDecisionView


class ApprovalHistoryView(_ContractModel):
    sequence: int
    id: UUID
    request_id: UUID
    occurred_at: datetime
    actor_id: str
    actor_kind: str
    action: str
    status_from: ApprovalStatus | None
    status_to: ApprovalStatus | None
    details: dict[str, Any]


class ArtifactAssociationView(_ContractModel):
    request_id: UUID
    gate_type: GateType
    has_artifact: bool
    artifact_id: UUID | None
    artifact_type: str | None
    version: int | None
    version_id: UUID | None
    content_hash: str | None
    schema_version: int | None
    exists: bool
    current: bool
    status: str | None
    freshness: str | None
    usable: bool
    stale_reason: str | None
    latest_version: int | None
    latest_status: str | None


@dataclass(frozen=True, slots=True)
class StoredApprovalCommand:
    idempotency_key: str
    command_type: str
    actor_id: str
    payload_hash: str
    result: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ApprovalOutboxEvent:
    id: UUID
    aggregate_type: str
    aggregate_id: UUID
    event_type: str
    schema_version: str
    payload: dict[str, Any]
    occurred_at: datetime
