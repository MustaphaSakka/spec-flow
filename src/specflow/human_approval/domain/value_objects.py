from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from .errors import InvalidApprovalRequestError, InvalidDecisionError

_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
MAX_COMMENT_LENGTH = 2000
RESERVED_SIMULATED_OPERATOR_ID = "simulated-approver"
APPROVAL_READ_PERMISSION = "approval.read"
APPROVAL_DECIDE_PERMISSION = "approval.decide"
ALLOWED_OPERATOR_ROLES = frozenset({"maintainer", "operator"})


class GateType(StrEnum):
    SPEC = "SPEC"
    PLAN = "PLAN"
    PR = "PR"


class TargetType(StrEnum):
    ARTIFACT = "ARTIFACT"
    WORKFLOW_GATE = "WORKFLOW_GATE"


class ApprovalStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class DecisionOutcome(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


EXPECTED_ARTIFACT_TYPE_BY_GATE: dict[GateType, str] = {
    GateType.SPEC: "FUNCTIONAL_SPECIFICATION",
    GateType.PLAN: "IMPLEMENTATION_PLAN",
}


def target_type_for_gate(gate_type: GateType) -> TargetType:
    return TargetType.WORKFLOW_GATE if gate_type is GateType.PR else TargetType.ARTIFACT


def status_for_decision(outcome: DecisionOutcome) -> ApprovalStatus:
    return ApprovalStatus.APPROVED if outcome is DecisionOutcome.APPROVED else ApprovalStatus.REJECTED


def validate_comment(comment: str | None) -> str | None:
    if comment is None:
        return None
    trimmed = comment.strip()
    if not trimmed:
        return None
    if len(trimmed) > MAX_COMMENT_LENGTH:
        raise InvalidDecisionError(f"comment must be at most {MAX_COMMENT_LENGTH} characters")
    return trimmed


@dataclass(frozen=True, slots=True)
class OperatorPrincipal:
    """Identité locale d'opérateur (autorisation locale, pas d'authentification réelle)."""

    operator_id: str
    roles: frozenset[str]
    permissions: frozenset[str]

    def __post_init__(self) -> None:
        if not self.operator_id or not self.operator_id.strip():
            raise InvalidDecisionError("operator_id must not be blank")
        if self.operator_id == RESERVED_SIMULATED_OPERATOR_ID:
            raise InvalidDecisionError("simulated-approver cannot be used for real human approvals")
        if not self.roles:
            raise InvalidDecisionError("operator requires at least one role")
        if not self.permissions:
            raise InvalidDecisionError("operator requires at least one permission")

    @property
    def kind(self) -> str:
        return "HUMAN"

    def can_read(self) -> bool:
        return bool(self.roles.intersection(ALLOWED_OPERATOR_ROLES)) and APPROVAL_READ_PERMISSION in self.permissions

    def can_decide(self, gate_type: GateType) -> bool:
        if not self.roles.intersection(ALLOWED_OPERATOR_ROLES):
            return False
        gate_permission = f"{APPROVAL_DECIDE_PERMISSION}.{gate_type.value.lower()}"
        return APPROVAL_DECIDE_PERMISSION in self.permissions or gate_permission in self.permissions


@dataclass(frozen=True, slots=True)
class ArtifactTarget:
    scope_id: UUID
    artifact_id: UUID
    artifact_type: str
    version: int
    version_id: UUID
    content_hash: str
    schema_version: int

    def __post_init__(self) -> None:
        if self.version <= 0 or self.schema_version <= 0:
            raise InvalidApprovalRequestError("artifact version and schema_version must be positive")
        if not _HASH_RE.match(self.content_hash):
            raise InvalidApprovalRequestError("artifact content_hash must be a sha256 hash")
        if not self.artifact_type:
            raise InvalidApprovalRequestError("artifact_type is required")

    def identity(self) -> tuple[UUID, UUID, int, str, int]:
        return (self.artifact_id, self.version_id, self.version, self.content_hash, self.schema_version)
