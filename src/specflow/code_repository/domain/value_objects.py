from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from urllib.parse import urlparse

from .errors import InvalidRepositoryError, ProtectedBranchError

_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$")
_COMMIT_SHA_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_REPOSITORY_FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_WORKFLOW_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
PROTECTED_BRANCHES = frozenset({"main", "master", "develop", "development", "release", "production"})


class WorkspaceStatus(StrEnum):
    CREATING = "CREATING"
    READY = "READY"
    ACTIVE = "ACTIVE"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CLEANUP_PENDING = "CLEANUP_PENDING"
    CLEANED = "CLEANED"


def validate_repository_full_name(value: str) -> str:
    if not _REPOSITORY_FULL_NAME_RE.match(value):
        raise InvalidRepositoryError("repository full_name must look like owner/name")
    return value


def validate_branch_name(
    value: str,
    *,
    protected: frozenset[str] = PROTECTED_BRANCHES,
    allow_protected: bool = False,
) -> str:
    if (
        not _BRANCH_RE.match(value)
        or ".." in value
        or value.startswith("-")
        or value.endswith("/")
        or "//" in value
        or any(part in ("", ".", "..") for part in value.split("/"))
    ):
        raise InvalidRepositoryError(f"invalid git branch name: {value!r}")
    if not allow_protected and value in protected:
        raise ProtectedBranchError(f"branch {value!r} is protected")
    return value


def branch_name_for_workflow(workflow_run_id: str, *, protected: frozenset[str] = PROTECTED_BRANCHES) -> str:
    if not _WORKFLOW_ID_RE.match(workflow_run_id):
        raise InvalidRepositoryError("workflow_run_id must be a UUID string")
    return validate_branch_name(f"specflow/{workflow_run_id}", protected=protected)


def validate_commit_sha(value: str) -> str:
    if not _COMMIT_SHA_RE.match(value):
        raise InvalidRepositoryError("commit sha must be a 40 or 64 lowercase hex digest")
    return value


def validate_clone_source(source: str) -> str:
    if not source or not source.strip() or source != source.strip():
        raise InvalidRepositoryError("clone source must be a non-empty path or https URL")
    if any(ord(char) < 32 or ord(char) == 127 for char in source):
        raise InvalidRepositoryError("clone source contains control characters")
    if source.startswith("-"):
        raise InvalidRepositoryError("clone source must not begin with '-'")
    if source.startswith(("http://", "https://")):
        parsed = urlparse(source)
        if parsed.scheme != "https":
            raise InvalidRepositoryError("only https clone URLs are accepted")
        if not parsed.hostname or parsed.username is not None or parsed.password is not None:
            raise InvalidRepositoryError("clone URL must not contain credentials")
        if parsed.query or parsed.fragment:
            raise InvalidRepositoryError("clone URL must not contain query or fragment")
        return source.rstrip("/")
    if "://" in source or source.startswith("git@"):
        raise InvalidRepositoryError("unsupported clone source scheme")
    path = Path(source)
    if not path.is_absolute():
        raise InvalidRepositoryError("local clone source must be an absolute registered path")
    if ".." in path.parts:
        raise InvalidRepositoryError("local clone source must not contain parent traversal")
    return str(path)


@dataclass(frozen=True, slots=True)
class RegisteredRepository:
    repository_id: int
    full_name: str
    clone_source: str
    default_branch: str
    active: bool
    created_at: datetime

    def __post_init__(self) -> None:
        if self.created_at.tzinfo is None or self.created_at.utcoffset() is None:
            raise InvalidRepositoryError("created_at must be timezone-aware")
        if self.repository_id <= 0:
            raise InvalidRepositoryError("repository_id must be positive")
        validate_repository_full_name(self.full_name)
        validate_clone_source(self.clone_source)
        validate_branch_name(self.default_branch, allow_protected=True)
