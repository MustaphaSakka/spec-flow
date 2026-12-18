from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal
from uuid import UUID

from .errors import InvalidValueError

_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,198}[A-Za-z0-9._/-]$|^[A-Za-z0-9]$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_PROTECTED_BRANCHES = frozenset({"main", "master", "develop"})


def validate_outbound_branch(branch: str, *, protected: bool = False) -> str:
    if not isinstance(branch, str) or not _BRANCH_RE.match(branch):
        raise InvalidValueError("branch name is invalid")
    if ".." in branch or "//" in branch or branch.endswith("/") or branch.endswith(".lock"):
        raise InvalidValueError("branch name is invalid")
    if not protected and branch in _PROTECTED_BRANCHES:
        raise InvalidValueError("branch is protected and cannot be pushed by SpecFlow")
    return branch


def validate_commit_sha(sha: str) -> str:
    if not isinstance(sha, str) or not _SHA_RE.match(sha):
        raise InvalidValueError("commit_sha must be a lowercase git commit SHA")
    return sha


def validate_sha256(value: str) -> str:
    if not isinstance(value, str) or not _HASH_RE.match(value):
        raise InvalidValueError("hash must be sha256:<64 hex>")
    return value


@dataclass(frozen=True, slots=True)
class PullRequestRecord:
    """Enregistrement persistant d'une Pull Request GitHub idempotente (sans secret)."""

    id: UUID
    workflow_run_id: UUID
    workflow_step_id: UUID | None
    repository_id: int
    repository_full_name: str
    installation_id: int
    source_branch: str
    base_branch: str
    commit_sha: str
    title: str
    body_hash: str
    proposal_hash: str
    state: Literal["PENDING", "OPEN", "CLOSED"]
    idempotency_key: str
    github_pr_id: int | None
    github_pr_number: int | None
    github_url: str | None
    created_at: datetime
    updated_at: datetime
    reconciled_at: datetime | None
    attempts: int
    last_error_code: str | None

    def __post_init__(self) -> None:
        if not self.repository_full_name or "/" not in self.repository_full_name:
            raise InvalidValueError("repository_full_name is required")
        if self.installation_id <= 0 or self.repository_id <= 0:
            raise InvalidValueError("repository and installation identifiers must be positive")
        validate_outbound_branch(self.source_branch)
        validate_outbound_branch(self.base_branch, protected=True)
        if self.source_branch == self.base_branch:
            raise InvalidValueError("source and base branches must differ")
        validate_commit_sha(self.commit_sha)
        validate_sha256(self.body_hash)
        validate_sha256(self.proposal_hash)
        if not self.title.strip() or len(self.title) > 256:
            raise InvalidValueError("title must be non-empty and bounded")
        if self.state not in ("PENDING", "OPEN", "CLOSED"):
            raise InvalidValueError("invalid pull request state")
        if self.state == "OPEN" and (self.github_pr_id is None or self.github_pr_number is None or not self.github_url):
            raise InvalidValueError("an OPEN pull request record requires GitHub identifiers")
        if self.attempts < 0:
            raise InvalidValueError("attempts must be non-negative")
        if not self.idempotency_key or len(self.idempotency_key) > 200:
            raise InvalidValueError("idempotency_key is required")


@dataclass(frozen=True, slots=True)
class RemotePullRequest:
    github_pr_id: int
    number: int
    html_url: str
    state: str
    source_branch: str
    base_branch: str
    head_sha: str
    title: str = field(repr=False)

    def __post_init__(self) -> None:
        if self.github_pr_id <= 0 or self.number <= 0:
            raise InvalidValueError("GitHub PR identifiers must be positive")
        if not self.html_url.startswith("https://") or len(self.html_url) > 500:
            raise InvalidValueError("html_url must be an https URL")
        if self.state not in ("open", "closed"):
            raise InvalidValueError("remote PR state must be open or closed")
        validate_outbound_branch(self.source_branch)
        validate_outbound_branch(self.base_branch, protected=True)
        validate_commit_sha(self.head_sha)


@dataclass(frozen=True, slots=True)
class PullRequestEventRecord:
    id: UUID
    workflow_run_id: UUID
    pull_request_id: UUID | None
    event_type: str
    details: dict[str, object]
    occurred_at: datetime
