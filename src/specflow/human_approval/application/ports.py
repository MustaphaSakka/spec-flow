from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

from ..domain.model import ApprovalDecision, ApprovalHistoryEntry, ApprovalRequest
from ..domain.value_objects import ArtifactTarget, OperatorPrincipal
from .contracts import (
    ApprovalOutboxEvent,
    StoredApprovalCommand,
)


class ApprovalLogger(Protocol):
    def info(self, event: str, **fields: object) -> None: ...

    def warning(self, event: str, **fields: object) -> None: ...

    def error(self, event: str, **fields: object) -> None: ...


class ApprovalMetrics(Protocol):
    def increment(self, name: str, value: int = 1) -> None: ...


class NullApprovalLogger:
    def info(self, event: str, **fields: object) -> None:
        del event, fields

    def warning(self, event: str, **fields: object) -> None:
        del event, fields

    def error(self, event: str, **fields: object) -> None:
        del event, fields


class NoOpApprovalMetrics:
    def increment(self, name: str, value: int = 1) -> None:
        del name, value


@dataclass(frozen=True, slots=True)
class ArtifactTargetValidity:
    found: bool
    current: bool
    reason: str | None = None
    artifact_type: str | None = None
    status: str | None = None
    freshness: str | None = None
    usable: bool = False
    latest_version: int | None = None
    latest_status: str | None = None


class ArtifactStatusPort(Protocol):
    """Lecture publiée de l'état d'un artefact (M2) sans couplage de persistance."""

    def inspect(self, target: ArtifactTarget) -> ArtifactTargetValidity: ...


class IdentityProviderPort(Protocol):
    """Résolution d'identité locale d'opérateur (fail-closed si inconnue/injoignable)."""

    def resolve(self, operator_id: str) -> OperatorPrincipal | None: ...


class HumanApprovalUnitOfWork(Protocol):
    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

    def insert_request_if_absent(self, request: ApprovalRequest) -> bool: ...
    def find_request_by_idempotency_key(self, idempotency_key: str) -> ApprovalRequest | None: ...
    def get_request(self, request_id: UUID, *, for_update: bool = False) -> ApprovalRequest | None: ...
    def update_request_status(self, request: ApprovalRequest) -> bool: ...
    def get_decision(self, request_id: UUID) -> ApprovalDecision | None: ...
    def insert_decision(self, decision: ApprovalDecision) -> None: ...
    def append_history(self, entry: ApprovalHistoryEntry) -> None: ...
    def list_history(self, request_id: UUID | None = None) -> list[ApprovalHistoryEntry]: ...
    def list_pending_requests(self) -> list[ApprovalRequest]: ...
    def list_requests_for_workflow(self, workflow_run_id: UUID) -> list[ApprovalRequest]: ...
    def get_command(self, idempotency_key: str) -> StoredApprovalCommand | None: ...
    def save_command(self, command: StoredApprovalCommand) -> None: ...
    def append_event(self, event: ApprovalOutboxEvent) -> None: ...


class HumanApprovalUnitOfWorkFactory(Protocol):
    def create(self) -> HumanApprovalUnitOfWork: ...


__all__ = [
    "ApprovalLogger",
    "ApprovalMetrics",
    "ArtifactStatusPort",
    "ArtifactTargetValidity",
    "HumanApprovalUnitOfWork",
    "HumanApprovalUnitOfWorkFactory",
    "IdentityProviderPort",
    "NoOpApprovalMetrics",
    "NullApprovalLogger",
    "datetime",
]
