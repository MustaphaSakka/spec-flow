from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from ..domain.model import WorkflowRun
from .contracts import (
    ArtifactRefPayload,
    ArtifactSnapshot,
    CachedArtifactScope,
    ProducedArtifactRef,
    ProducedExternalReference,
    StepExecutionRequest,
    StepExecutionResult,
    StoredCommand,
    ValidationSnapshot,
    WorkflowOutboxEvent,
    WorkflowTransitionRecord,
)


class InboxParticipant(Protocol):
    def mark_processed(self, message_id: UUID, lease_owner: str, lease_epoch: int, processed_at: datetime) -> bool: ...


class SddPort(Protocol):
    """Port applicatif publié du SDD Engine M2."""

    def create_scope(
        self,
        *,
        scope_id: UUID,
        project_key: str,
        change_key: str,
        profile_key: str,
        profile_version: int,
        idempotency_key: str,
    ) -> UUID: ...

    def get_artifact_scope(self, artifact_id: UUID) -> tuple[UUID, str] | None: ...

    def list_artifacts(self, scope_id: UUID) -> list[ArtifactSnapshot]: ...

    def get_artifact_content(self, artifact_id: UUID, version: int) -> dict[str, Any]: ...

    def propose_artifact_version(
        self,
        *,
        scope_id: UUID,
        artifact_type: str,
        schema_version: int,
        content: dict[str, object],
        caller_role: str,
        caller_actor_id: str,
        invocation_id: str,
        idempotency_key: str,
        artifact_id: UUID | None = None,
        expected_version: int | None = None,
        upstream_refs: Sequence[ArtifactRefPayload] = (),
        agent_version: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
    ) -> ProducedArtifactRef: ...

    def submit_for_validation(
        self,
        *,
        artifact_id: UUID,
        version_id: UUID,
        caller_role: str,
        caller_actor_id: str,
        invocation_id: str,
        idempotency_key: str,
        expected_version: int | None = None,
        agent_version: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
    ) -> ValidationSnapshot: ...

    def record_external_reference(
        self,
        *,
        scope_id: UUID,
        kind: str,
        external_id: str,
        external_version: str,
        content_hash: str,
        source_context: str,
        caller_role: str,
        caller_actor_id: str,
        invocation_id: str,
        idempotency_key: str,
        agent_version: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
    ) -> ProducedExternalReference: ...


@dataclass(frozen=True, slots=True)
class ApprovalGateRequest:
    workflow_run_id: UUID
    workflow_step_id: UUID | None
    step_name: str
    gate_type: str
    scope_id: UUID
    artifact_id: UUID | None = None
    artifact_type: str | None = None
    artifact_version: int | None = None
    artifact_version_id: UUID | None = None
    content_hash: str | None = None
    schema_version: int | None = None
    correlation_id: str = ""
    idempotency_key: str = ""
    requested_by: str = "workflow_orchestrator"
    pr_proposal: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class ApprovalGateHandle:
    request_id: str
    status: str


class ApprovalPort(Protocol):
    """Port publié vers Human Approval (création idempotente d'une demande de porte)."""

    def request_approval(self, request: ApprovalGateRequest) -> ApprovalGateHandle: ...


@dataclass(frozen=True, slots=True)
class WorkspaceSnapshot:
    workspace_id: UUID
    workflow_run_id: UUID
    repository_id: int
    branch_name: str
    base_commit_sha: str
    head_commit_sha: str | None
    status: str
    base_branch: str = "main"


class WorkspaceStepPort(Protocol):
    """Port workflow vers Code Repository (workspace isolé et cycle de vie)."""

    def ensure_workspace(self, workflow_run_id: UUID, repository_id: int) -> WorkspaceSnapshot: ...
    def activate_workspace(self, workflow_run_id: UUID) -> WorkspaceSnapshot: ...
    def get_workspace(self, workflow_run_id: UUID) -> WorkspaceSnapshot | None: ...
    def complete_workspace(self, workflow_run_id: UUID) -> WorkspaceSnapshot: ...
    def fail_workspace(self, workflow_run_id: UUID, error_code: str) -> WorkspaceSnapshot: ...
    def get_workspace_diff(self, workflow_run_id: UUID, *, max_chars: int = 60_000) -> str: ...


class StepExecutorPort(Protocol):
    def execute(self, request: StepExecutionRequest) -> StepExecutionResult: ...


class GatePolicy(Protocol):
    def requires_approval(self, artifact_type: str) -> bool: ...


class WorkflowUnitOfWork(Protocol):
    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

    @property
    def inbox(self) -> InboxParticipant: ...

    def get_workflow(self, workflow_id: UUID, *, for_update: bool = False) -> WorkflowRun | None: ...
    def find_active_workflow_by_issue(self, repository_id: int, issue_number: int) -> WorkflowRun | None: ...
    def find_latest_workflow_by_issue(self, repository_id: int, issue_number: int) -> WorkflowRun | None: ...
    def find_active_workflow_by_scope(self, scope_id: UUID) -> WorkflowRun | None: ...
    def find_workflow_by_request_event(self, event_id: UUID) -> WorkflowRun | None: ...
    def find_workflow_by_idempotency_key(self, key: str) -> WorkflowRun | None: ...
    def save_workflow(self, run: WorkflowRun, *, created: bool) -> None: ...
    def append_transition(self, record: WorkflowTransitionRecord) -> None: ...
    def append_outbox_event(self, event: WorkflowOutboxEvent) -> None: ...
    def get_command(self, idempotency_key: str) -> StoredCommand | None: ...
    def save_command(self, command: StoredCommand) -> None: ...
    def get_cached_artifact_scope(self, artifact_id: UUID) -> CachedArtifactScope | None: ...
    def save_cached_artifact_scope(self, entry: CachedArtifactScope) -> None: ...
    def find_claimable_step(self, now: datetime) -> tuple[UUID, UUID] | None: ...
    def lock_step(self, step_id: UUID, *, skip_locked: bool = False) -> bool: ...
    def find_step_run_id(self, step_id: UUID) -> UUID | None: ...
    def find_expired_step(self, now: datetime) -> tuple[UUID, UUID] | None: ...
    def confirm_step_fence(self, step_id: UUID, lease_owner: str, lease_epoch: int) -> bool: ...
    def list_active_workflows(self) -> list[WorkflowRun]: ...


class WorkflowUnitOfWorkFactory(Protocol):
    def create(self) -> WorkflowUnitOfWork: ...


class WorkflowLogger(Protocol):
    def info(self, event: str, **fields: object) -> None: ...
    def warning(self, event: str, **fields: object) -> None: ...
    def error(self, event: str, **fields: object) -> None: ...


class WorkflowMetrics(Protocol):
    def increment(self, name: str, value: int = 1) -> None: ...
    def set_gauge(self, name: str, value: float) -> None: ...
    def observe_seconds(self, name: str, seconds: float) -> None: ...
