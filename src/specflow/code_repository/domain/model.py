from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from .errors import InvalidRepositoryError, UnsafePathError, WorkspaceStateError
from .value_objects import (
    PROTECTED_BRANCHES,
    WorkspaceStatus,
    branch_name_for_workflow,
    validate_branch_name,
    validate_commit_sha,
    validate_repository_full_name,
)


def _aware(value: datetime, name: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise InvalidRepositoryError(f"{name} must be timezone-aware")


@dataclass(frozen=True, slots=True)
class RepositoryWorkspace:
    id: UUID
    workflow_run_id: UUID
    repository_id: int
    repository_full_name: str
    base_branch: str
    base_commit_sha: str | None
    branch_name: str
    workspace_ref: str
    status: WorkspaceStatus
    head_commit_sha: str | None
    revision: int
    created_at: datetime
    updated_at: datetime
    ready_at: datetime | None = None
    completed_at: datetime | None = None
    cleanup_requested_at: datetime | None = None
    cleaned_at: datetime | None = None
    failure_code: str | None = None

    def __post_init__(self) -> None:
        if self.repository_id <= 0:
            raise InvalidRepositoryError("repository_id must be positive")
        validate_repository_full_name(self.repository_full_name)
        validate_branch_name(self.base_branch, allow_protected=True)
        if self.base_commit_sha is not None:
            validate_commit_sha(self.base_commit_sha)
        expected_branch = branch_name_for_workflow(str(self.workflow_run_id))
        if self.branch_name != expected_branch:
            raise InvalidRepositoryError("workspace branch must equal specflow/<workflow-run-id>")
        if (
            not self.workspace_ref
            or "/" in self.workspace_ref
            or "\\" in self.workspace_ref
            or self.workspace_ref in (".", "..")
        ):
            raise UnsafePathError("workspace_ref must be a single safe path segment")
        if self.workspace_ref != str(self.workflow_run_id):
            raise UnsafePathError("workspace_ref must equal the workflow run UUID")
        if self.revision <= 0:
            raise InvalidRepositoryError("revision must be positive")
        _aware(self.created_at, "created_at")
        _aware(self.updated_at, "updated_at")
        for name, value in (
            ("ready_at", self.ready_at),
            ("completed_at", self.completed_at),
            ("cleanup_requested_at", self.cleanup_requested_at),
            ("cleaned_at", self.cleaned_at),
        ):
            if value is not None:
                _aware(value, name)
        if self.head_commit_sha is not None:
            validate_commit_sha(self.head_commit_sha)

    @classmethod
    def create_pending(
        cls,
        *,
        workspace_id: UUID,
        workflow_run_id: UUID,
        repository_id: int,
        repository_full_name: str,
        base_branch: str,
        now: datetime,
    ) -> RepositoryWorkspace:
        branch_name = branch_name_for_workflow(str(workflow_run_id))
        return cls(
            id=workspace_id,
            workflow_run_id=workflow_run_id,
            repository_id=repository_id,
            repository_full_name=repository_full_name,
            base_branch=base_branch,
            base_commit_sha=None,
            branch_name=branch_name,
            workspace_ref=str(workflow_run_id),
            status=WorkspaceStatus.CREATING,
            head_commit_sha=None,
            revision=1,
            created_at=now,
            updated_at=now,
        )

    def _updated(self, *, now: datetime, **changes: object) -> RepositoryWorkspace:
        values: dict[str, object] = {
            "id": self.id,
            "workflow_run_id": self.workflow_run_id,
            "repository_id": self.repository_id,
            "repository_full_name": self.repository_full_name,
            "base_branch": self.base_branch,
            "base_commit_sha": self.base_commit_sha,
            "branch_name": self.branch_name,
            "workspace_ref": self.workspace_ref,
            "status": self.status,
            "head_commit_sha": self.head_commit_sha,
            "revision": self.revision + 1,
            "created_at": self.created_at,
            "updated_at": now,
            "ready_at": self.ready_at,
            "completed_at": self.completed_at,
            "cleanup_requested_at": self.cleanup_requested_at,
            "cleaned_at": self.cleaned_at,
            "failure_code": self.failure_code,
        }
        values.update(changes)
        return RepositoryWorkspace(**values)  # type: ignore[arg-type]

    def mark_ready(self, base_commit_sha: str, now: datetime) -> RepositoryWorkspace:
        if self.status is not WorkspaceStatus.CREATING:
            raise WorkspaceStateError(f"cannot mark READY workspace from {self.status.value}")
        validate_commit_sha(base_commit_sha)
        return self._updated(
            now=now,
            status=WorkspaceStatus.READY,
            ready_at=now,
            failure_code=None,
            base_commit_sha=base_commit_sha,
            head_commit_sha=base_commit_sha,
        )

    def activate(self, now: datetime) -> RepositoryWorkspace:
        if self.status is WorkspaceStatus.ACTIVE:
            return self
        if self.status is not WorkspaceStatus.READY:
            raise WorkspaceStateError(f"cannot activate workspace from {self.status.value}")
        return self._updated(now=now, status=WorkspaceStatus.ACTIVE)

    def record_commit(self, commit_sha: str, now: datetime) -> RepositoryWorkspace:
        validate_commit_sha(commit_sha)
        if self.status is WorkspaceStatus.CLEANED or self.status is WorkspaceStatus.CLEANUP_PENDING:
            raise WorkspaceStateError("a cleaned or cleanup-pending workspace cannot accept commits")
        if self.status is WorkspaceStatus.FAILED:
            raise WorkspaceStateError("a failed workspace cannot accept commits")
        return self._updated(now=now, head_commit_sha=commit_sha)

    def complete(self, now: datetime) -> RepositoryWorkspace:
        if self.status is WorkspaceStatus.COMPLETED:
            return self
        if self.status not in (WorkspaceStatus.READY, WorkspaceStatus.ACTIVE):
            raise WorkspaceStateError(f"cannot complete workspace from {self.status.value}")
        return self._updated(now=now, status=WorkspaceStatus.COMPLETED, completed_at=now)

    def fail(self, error_code: str, now: datetime) -> RepositoryWorkspace:
        if self.status in (WorkspaceStatus.CLEANED, WorkspaceStatus.COMPLETED):
            raise WorkspaceStateError(f"cannot fail workspace from {self.status.value}")
        if self.status is WorkspaceStatus.FAILED:
            return self
        return self._updated(now=now, status=WorkspaceStatus.FAILED, failure_code=error_code[:100])

    def request_cleanup(self, now: datetime) -> RepositoryWorkspace:
        if self.status is WorkspaceStatus.CLEANED:
            return self
        if self.status is WorkspaceStatus.CLEANUP_PENDING:
            return self
        return self._updated(
            now=now,
            status=WorkspaceStatus.CLEANUP_PENDING,
            cleanup_requested_at=now,
        )

    def mark_cleaned(self, now: datetime) -> RepositoryWorkspace:
        if self.status is WorkspaceStatus.CLEANED:
            return self
        if self.status is not WorkspaceStatus.CLEANUP_PENDING:
            raise WorkspaceStateError(f"cannot mark CLEANED workspace from {self.status.value}")
        return self._updated(now=now, status=WorkspaceStatus.CLEANED, cleaned_at=now)

    @property
    def protected_branches(self) -> frozenset[str]:
        return PROTECTED_BRANCHES


@dataclass(frozen=True, slots=True)
class WorkspaceCommit:
    id: UUID
    workspace_id: UUID
    workflow_run_id: UUID
    branch_name: str
    commit_sha: str
    parent_commit_sha: str
    message: str
    task_keys: tuple[str, ...]
    agent_role: str
    files_changed: tuple[str, ...]
    change_hash: str
    idempotency_key: str
    created_at: datetime

    def __post_init__(self) -> None:
        validate_commit_sha(self.commit_sha)
        validate_commit_sha(self.parent_commit_sha)
        validate_branch_name(self.branch_name)
        validate_commit_sha(self.commit_sha)
        if not self.message.strip():
            raise InvalidRepositoryError("commit message is required")
        if not self.agent_role.strip():
            raise InvalidRepositoryError("commit agent_role is required")
        if not self.change_hash.startswith("sha256:") or len(self.change_hash) != 71:
            raise InvalidRepositoryError("commit change_hash must be sha256")
        if not self.idempotency_key.strip():
            raise InvalidRepositoryError("commit idempotency_key is required")
        _aware(self.created_at, "created_at")
