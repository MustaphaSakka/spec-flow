from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from uuid import UUID

from ..domain.model import RepositoryWorkspace, WorkspaceCommit
from ..domain.value_objects import RegisteredRepository


@dataclass(frozen=True, slots=True)
class GitPrepareResult:
    base_commit_sha: str
    branch_name: str
    head_commit_sha: str


@dataclass(frozen=True, slots=True)
class GitCommitSnapshot:
    commit_sha: str
    parent_commit_sha: str
    message: str
    files_changed: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GitCredential:
    username: str
    password: str
    host: str


class GitCredentialProviderPort(Protocol):
    """Fournit un credential éphémère pour un clone HTTPS sans jamais l'exposer dans les URLs/logs."""

    def credentials_for(self, source: str) -> GitCredential | None: ...


class GitBackendPort(Protocol):
    def clone_and_prepare_branch(
        self,
        *,
        source: str,
        destination: Path,
        base_branch: str,
        branch_name: str,
    ) -> GitPrepareResult: ...

    def has_uncommitted_changes(self, workspace_path: Path) -> bool: ...

    def commit_all(self, workspace_path: Path, *, message: str) -> GitCommitSnapshot: ...

    def inspect_head(self, workspace_path: Path) -> GitCommitSnapshot: ...

    def current_head(self, workspace_path: Path) -> str: ...

    def diff_range(
        self,
        workspace_path: Path,
        base_commit_sha: str,
        head_commit_sha: str,
        *,
        max_chars: int,
    ) -> str: ...


class CodeRepositoryUnitOfWork(Protocol):
    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

    def upsert_registered_repository(self, repository: RegisteredRepository) -> None: ...
    def get_registered_repository(self, repository_id: int) -> RegisteredRepository | None: ...
    def get_workspace(self, workflow_run_id: UUID, *, for_update: bool = False) -> RepositoryWorkspace | None: ...
    def get_workspace_by_id(self, workspace_id: UUID, *, for_update: bool = False) -> RepositoryWorkspace | None: ...
    def insert_workspace(self, workspace: RepositoryWorkspace) -> bool: ...
    def save_workspace(self, workspace: RepositoryWorkspace) -> None: ...
    def get_commit_by_idempotency(self, workspace_id: UUID, idempotency_key: str) -> WorkspaceCommit | None: ...
    def get_commit_by_sha(self, workspace_id: UUID, commit_sha: str) -> WorkspaceCommit | None: ...
    def insert_commit(self, commit: WorkspaceCommit) -> bool: ...


class CodeRepositoryUnitOfWorkFactory(Protocol):
    def create(self) -> CodeRepositoryUnitOfWork: ...


class CodeRepositoryLogger(Protocol):
    def info(self, event: str, **fields: object) -> None: ...
    def warning(self, event: str, **fields: object) -> None: ...
    def error(self, event: str, **fields: object) -> None: ...


class CodeRepositoryMetrics(Protocol):
    def increment(self, name: str, value: int = 1) -> None: ...

    def observe_seconds(self, name: str, seconds: float) -> None: ...

    def set_gauge(self, name: str, value: float) -> None: ...


class NullCodeRepositoryLogger:
    def info(self, event: str, **fields: object) -> None:
        del event, fields

    def warning(self, event: str, **fields: object) -> None:
        del event, fields

    def error(self, event: str, **fields: object) -> None:
        del event, fields


class NoOpCodeRepositoryMetrics:
    def increment(self, name: str, value: int = 1) -> None:
        del name, value

    def observe_seconds(self, name: str, seconds: float) -> None:
        del name, seconds

    def set_gauge(self, name: str, value: float) -> None:
        del name, value


@dataclass(frozen=True, slots=True)
class WorkspaceExecutionInfo:
    workspace_id: UUID
    workflow_run_id: UUID
    branch_name: str
    base_commit_sha: str
    head_commit_sha: str
    host_path: Path
    clean: bool
    status: str


@dataclass(frozen=True, slots=True)
class WorkspaceLimits:
    max_file_bytes: int = 512 * 1024
    max_list_entries: int = 500
    max_search_results: int = 100
    max_search_file_bytes: int = 512 * 1024
    max_commit_message_chars: int = 2000

    def __post_init__(self) -> None:
        if (
            min(
                self.max_file_bytes,
                self.max_list_entries,
                self.max_search_results,
                self.max_search_file_bytes,
                self.max_commit_message_chars,
            )
            <= 0
        ):
            raise ValueError("workspace limits must be positive")
