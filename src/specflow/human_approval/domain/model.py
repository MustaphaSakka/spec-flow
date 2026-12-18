from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from .errors import InvalidApprovalRequestError, InvalidDecisionError
from .value_objects import (
    EXPECTED_ARTIFACT_TYPE_BY_GATE,
    RESERVED_SIMULATED_OPERATOR_ID,
    ApprovalStatus,
    ArtifactTarget,
    DecisionOutcome,
    GateType,
    OperatorPrincipal,
    PullRequestProposal,
    TargetType,
    status_for_decision,
    target_type_for_gate,
    validate_comment,
)


def _require_aware(value: datetime, field_name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidApprovalRequestError(f"{field_name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    id: UUID
    workflow_run_id: UUID
    workflow_step_id: UUID | None
    workflow_step_name: str
    gate_type: GateType
    status: ApprovalStatus
    target: ArtifactTarget | None
    requested_by: str
    policy_version: str
    idempotency_key: str
    correlation_id: str
    created_at: datetime
    decided_at: datetime | None = None
    request_hash: str = ""
    proposal: PullRequestProposal | None = None

    def __post_init__(self) -> None:
        if not self.workflow_step_name:
            raise InvalidApprovalRequestError("workflow_step_name is required")
        if not self.requested_by or not self.correlation_id or not self.idempotency_key:
            raise InvalidApprovalRequestError("requested_by, correlation_id and idempotency_key are required")
        _require_aware(self.created_at, "created_at")
        if self.decided_at is not None:
            _require_aware(self.decided_at, "decided_at")
        if self.gate_type is GateType.PR:
            if self.target is not None:
                raise InvalidApprovalRequestError("PR gate request must not reference an artifact")
        else:
            if self.target is None:
                raise InvalidApprovalRequestError("SPEC/PLAN gate request requires an artifact target")
            if self.proposal is not None:
                raise InvalidApprovalRequestError("SPEC/PLAN gate request must not include a PR proposal")
            expected_type = EXPECTED_ARTIFACT_TYPE_BY_GATE[self.gate_type]
            if self.target.artifact_type != expected_type:
                raise InvalidApprovalRequestError(f"{self.gate_type.value} gate requires artifact type {expected_type}")
        if self.status is ApprovalStatus.PENDING and self.decided_at is not None:
            raise InvalidApprovalRequestError("pending request must not have decided_at")
        if self.status is not ApprovalStatus.PENDING and self.decided_at is None:
            raise InvalidApprovalRequestError("decided request requires decided_at")

    @property
    def target_type(self) -> TargetType:
        return target_type_for_gate(self.gate_type)

    @property
    def scope_id(self) -> UUID | None:
        return self.target.scope_id if self.target is not None else None

    @property
    def proposal_hash(self) -> str | None:
        return self.proposal.content_hash() if self.proposal is not None else None

    def apply_decision(self, outcome: DecisionOutcome, decided_at: datetime) -> ApprovalRequest:
        if self.status is not ApprovalStatus.PENDING:
            from .errors import ApprovalRequestAlreadyDecidedError

            raise ApprovalRequestAlreadyDecidedError("approval request has already been decided")
        _require_aware(decided_at, "decided_at")
        return ApprovalRequest(
            id=self.id,
            workflow_run_id=self.workflow_run_id,
            workflow_step_id=self.workflow_step_id,
            workflow_step_name=self.workflow_step_name,
            gate_type=self.gate_type,
            status=status_for_decision(outcome),
            target=self.target,
            requested_by=self.requested_by,
            policy_version=self.policy_version,
            idempotency_key=self.idempotency_key,
            correlation_id=self.correlation_id,
            created_at=self.created_at,
            decided_at=decided_at,
            request_hash=self.request_hash,
            proposal=self.proposal,
        )


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    id: UUID
    request_id: UUID
    operator_id: str
    operator_roles: tuple[str, ...]
    decision: DecisionOutcome
    comment: str | None
    decided_at: datetime

    def __post_init__(self) -> None:
        if not self.operator_id or not self.operator_id.strip():
            raise InvalidDecisionError("operator_id is required")
        if self.operator_id == RESERVED_SIMULATED_OPERATOR_ID:
            raise InvalidDecisionError("simulated-approver cannot record a real human decision")
        if not self.operator_roles:
            raise InvalidDecisionError("operator roles snapshot is required")
        if self.decided_at.tzinfo is None or self.decided_at.utcoffset() is None:
            raise InvalidDecisionError("decided_at must be timezone-aware")
        validate_comment(self.comment)

    @classmethod
    def create(
        cls,
        *,
        decision_id: UUID,
        request_id: UUID,
        principal: OperatorPrincipal,
        decision: DecisionOutcome,
        comment: str | None,
        decided_at: datetime,
    ) -> ApprovalDecision:
        return cls(
            id=decision_id,
            request_id=request_id,
            operator_id=principal.operator_id,
            operator_roles=tuple(sorted(principal.roles)),
            decision=decision,
            comment=validate_comment(comment),
            decided_at=decided_at,
        )


@dataclass(frozen=True, slots=True)
class ApprovalHistoryEntry:
    id: UUID
    request_id: UUID
    occurred_at: datetime
    actor_id: str
    actor_kind: str
    action: str
    status_from: ApprovalStatus | None
    status_to: ApprovalStatus | None
    details: dict[str, Any]
    sequence: int = 0

    def __post_init__(self) -> None:
        if not self.actor_id or not self.action:
            raise InvalidApprovalRequestError("history actor_id and action are required")
        if self.actor_kind not in ("HUMAN", "SYSTEM", "AGENT"):
            raise InvalidApprovalRequestError("history actor_kind is invalid")
        _require_aware(self.occurred_at, "occurred_at")
