from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RegisterRepositoryCommand(_ContractModel):
    repository_id: int = Field(gt=0)
    full_name: str = Field(min_length=3, max_length=200)
    clone_source: str = Field(min_length=1, max_length=1000)
    default_branch: str = Field(min_length=1, max_length=200)
    active: bool = True


class RegisteredRepositoryView(_ContractModel):
    repository_id: int
    full_name: str
    clone_source: str
    default_branch: str
    active: bool
    created_at: datetime


class WorkspaceView(_ContractModel):
    id: UUID
    workflow_run_id: UUID
    repository_id: int
    repository_full_name: str
    base_branch: str
    base_commit_sha: str | None
    branch_name: str
    workspace_ref: str
    status: str
    head_commit_sha: str | None
    revision: int
    created_at: datetime
    updated_at: datetime
    ready_at: datetime | None
    completed_at: datetime | None
    cleanup_requested_at: datetime | None
    cleaned_at: datetime | None
    failure_code: str | None


class CommitWorkspaceCommand(_ContractModel):
    workflow_run_id: UUID
    message: str = Field(min_length=1, max_length=2000)
    task_keys: tuple[str, ...] = Field(default=(), max_length=100)
    agent_role: str = Field(default="coding_agent", min_length=1, max_length=100)
    idempotency_key: str = Field(min_length=1, max_length=200)


class WorkspaceCommitView(_ContractModel):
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
    created_at: datetime
    created: bool = True


class WorkspaceFileView(_ContractModel):
    path: str
    content: str
    size_bytes: int


class WorkspaceFileWriteResult(_ContractModel):
    path: str
    size_bytes: int
    created: bool


class WorkspaceExecutionTarget(_ContractModel):
    workspace_id: UUID
    workflow_run_id: UUID
    branch_name: str
    head_commit_sha: str
    clean: bool
    status: str
