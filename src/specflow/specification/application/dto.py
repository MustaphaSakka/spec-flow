from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from ..domain.validation import SemanticAdvisory
from ..domain.value_objects import (
    ApprovalDecisionOutcome,
    ArtifactRef,
    ArtifactType,
    SchemaVersion,
    TraceElementKind,
)


@dataclass(frozen=True, slots=True)
class StoredCommand:
    idempotency_key: str
    command_type: str
    actor_id: str
    payload_hash: str
    result: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True, slots=True)
class AuditEntry:
    sequence: int
    id: UUID
    occurred_at: datetime
    actor_id: str
    action: str
    subject: str
    outcome: str
    details: dict[str, Any]
    previous_hash: str
    entry_hash: str


@dataclass(frozen=True, slots=True)
class OutboxEvent:
    id: UUID
    aggregate_type: str
    aggregate_id: UUID
    event_type: str
    schema_version: str
    payload: dict[str, Any]
    occurred_at: datetime
    published_at: datetime | None = None
    attempts: int = 0


@dataclass(frozen=True, slots=True)
class ApprovalRequestData:
    artifact_ref: ArtifactRef
    artifact_type: ArtifactType
    scope_id: UUID
    requested_by: str
    policy_version: str
    summary: str = ""


@dataclass(frozen=True, slots=True)
class ApprovalDecisionData:
    approval_ref: str
    decision: ApprovalDecisionOutcome
    content_hash: str
    schema_version: int
    approver_id: str | None
    decided_at: datetime
    expires_at: datetime | None = None
    policy_version: str | None = None
    rationale: str | None = None


@dataclass(frozen=True, slots=True)
class SemanticAnalysisRequest:
    artifact_ref: ArtifactRef
    artifact_type: ArtifactType
    schema_version: SchemaVersion
    content: dict[str, Any]
    rule_set_version: str
    profile_version: str


@dataclass(frozen=True, slots=True)
class TraceElementRecord:
    artifact_version_id: UUID
    kind: TraceElementKind
    element_key: str


def audit_payload_hash(payload: dict[str, Any]) -> str:
    from hashlib import sha256

    from ..domain.canonical import canonicalize_content

    return "sha256:" + sha256(canonicalize_content(payload)).hexdigest()


__all__ = [
    "ApprovalDecisionData",
    "ApprovalRequestData",
    "AuditEntry",
    "OutboxEvent",
    "SemanticAdvisory",
    "SemanticAnalysisRequest",
    "StoredCommand",
    "TraceElementRecord",
    "audit_payload_hash",
]
