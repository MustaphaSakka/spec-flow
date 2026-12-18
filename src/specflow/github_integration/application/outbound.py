from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol
from uuid import UUID

from ..domain.errors import GitHubOutboundError, InvalidValueError
from ..domain.model import RegisteredRepository
from ..domain.outbound import (
    PullRequestEventRecord,
    PullRequestRecord,
    RemotePullRequest,
    validate_commit_sha,
    validate_outbound_branch,
    validate_sha256,
)


@dataclass(frozen=True, slots=True)
class InstallationToken:
    """Jeton d'installation GitHub éphémère, jamais journalisé ni persisté."""

    token: str = field(repr=False)
    expires_at: datetime
    installation_id: int
    repository_full_name: str

    def __post_init__(self) -> None:
        if not self.token or len(self.token) > 4096:
            raise InvalidValueError("installation token is invalid")
        if self.expires_at.tzinfo is None or self.expires_at.utcoffset() is None:
            raise InvalidValueError("token expires_at must be timezone-aware")
        if self.installation_id <= 0:
            raise InvalidValueError("installation_id must be positive")


@dataclass(frozen=True, slots=True)
class EnsurePullRequestCommand:
    workflow_run_id: UUID
    workflow_step_id: UUID | None
    attempt: int
    repository_id: int
    title: str
    body: str
    source_branch: str
    base_branch: str
    commit_sha: str
    proposal_hash: str
    idempotency_key: str
    workspace_path: Path

    def __post_init__(self) -> None:
        if self.attempt < 1:
            raise InvalidValueError("attempt must be positive")
        if self.repository_id <= 0:
            raise InvalidValueError("repository_id must be positive")
        if not self.title.strip() or len(self.title) > 256:
            raise InvalidValueError("title must be non-empty and bounded")
        if not self.body.strip() or len(self.body) > 16384:
            raise InvalidValueError("body must be non-empty and bounded")
        validate_outbound_branch(self.source_branch)
        validate_outbound_branch(self.base_branch, protected=True)
        if self.source_branch == self.base_branch:
            raise InvalidValueError("source_branch must differ from base_branch")
        validate_commit_sha(self.commit_sha)
        validate_sha256(self.proposal_hash)
        if not self.idempotency_key or len(self.idempotency_key) > 200:
            raise InvalidValueError("idempotency_key is required")
        if not self.workspace_path.is_absolute():
            raise InvalidValueError("workspace_path must be absolute")


@dataclass(frozen=True, slots=True)
class GitHubPullRequestResult:
    record: PullRequestRecord
    created: bool
    reconciled: bool
    branch_pushed: bool


class GitHubRepositoryRegistryPort(Protocol):
    def find_by_repository_id(self, repository_id: int) -> RegisteredRepository | None: ...


class GitHubApiPort(Protocol):
    """Client GitHub REST minimal et auditable (aucune opération de fusion)."""

    def issue_installation_token(self, installation_id: int, repository_full_name: str) -> InstallationToken: ...

    def get_branch_head(self, repository_full_name: str, branch: str, token: InstallationToken) -> str | None: ...

    def find_open_pull_request(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        token: InstallationToken,
    ) -> RemotePullRequest | None: ...

    def create_pull_request(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        title: str,
        body: str,
        token: InstallationToken,
    ) -> RemotePullRequest: ...


class GitHubTokenProviderPort(Protocol):
    def get_token(self, installation_id: int, repository_full_name: str) -> InstallationToken: ...


class GitBranchPushPort(Protocol):
    """Pousse une branche contrôlée sans force via credential éphémère (jamais persisté)."""

    def push(
        self,
        *,
        workspace_path: Path,
        remote_url: str,
        branch: str,
        commit_sha: str,
        token: InstallationToken,
    ) -> None: ...


class PullRequestStoreUnitOfWork(Protocol):
    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

    def get_by_idempotency_key(self, idempotency_key: str) -> PullRequestRecord | None: ...
    def get_by_natural_key(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        commit_sha: str,
    ) -> PullRequestRecord | None: ...
    def get_by_github_number(self, repository_full_name: str, number: int) -> PullRequestRecord | None: ...
    def insert(self, record: PullRequestRecord) -> None: ...
    def update(self, record: PullRequestRecord) -> None: ...
    def append_event(self, event: PullRequestEventRecord) -> None: ...


class PullRequestStoreUnitOfWorkFactory(Protocol):
    def create(self) -> PullRequestStoreUnitOfWork: ...


class GitHubOutboundLogger(Protocol):
    def info(self, event: str, **fields: object) -> None: ...
    def warning(self, event: str, **fields: object) -> None: ...
    def error(self, event: str, **fields: object) -> None: ...


class GitHubOutboundMetrics(Protocol):
    def increment(self, name: str, value: int = 1) -> None: ...


class NullGitHubOutboundLogger:
    def info(self, event: str, **fields: object) -> None:
        del event, fields

    def warning(self, event: str, **fields: object) -> None:
        del event, fields

    def error(self, event: str, **fields: object) -> None:
        del event, fields


class NoOpGitHubOutboundMetrics:
    def increment(self, name: str, value: int = 1) -> None:
        del name, value


__all__ = [
    "EnsurePullRequestCommand",
    "GitBranchPushPort",
    "GitHubApiPort",
    "GitHubOutboundError",
    "GitHubOutboundLogger",
    "GitHubOutboundMetrics",
    "GitHubPullRequestResult",
    "GitHubRepositoryRegistryPort",
    "GitHubTokenProviderPort",
    "InstallationToken",
    "PullRequestStoreUnitOfWork",
    "PullRequestStoreUnitOfWorkFactory",
]
