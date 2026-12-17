from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from .errors import InvalidValueError

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_SAFE_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_FULL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_PAYLOAD_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def ensure_aware_datetime(value: object, field: str) -> datetime:
    """Valide un datetime timezone-aware."""
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidValueError(f"{field} must be a timezone-aware datetime")
    return value


def ensure_safe_code(value: object, field: str) -> str:
    """Valide un code de raison normalisé (sûr à journaliser)."""
    if not isinstance(value, str) or _SAFE_CODE_RE.fullmatch(value) is None:
        raise InvalidValueError(f"{field} must match {_SAFE_CODE_RE.pattern}")
    return value


def ensure_label(value: object) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 100:
        raise InvalidValueError("label name must be a non-blank string of at most 100 characters")
    if any(ord(ch) < 32 for ch in value):
        raise InvalidValueError("label name must not contain control characters")
    return value


@dataclass(frozen=True, slots=True)
class RepositoryId:
    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value <= 0:
            raise InvalidValueError("repository_id must be a positive integer")


@dataclass(frozen=True, slots=True)
class InstallationId:
    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value <= 0:
            raise InvalidValueError("installation_id must be a positive integer")


@dataclass(frozen=True, slots=True)
class IssueId:
    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value <= 0:
            raise InvalidValueError("issue_id must be a positive integer")


@dataclass(frozen=True, slots=True)
class IssueNumber:
    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value <= 0:
            raise InvalidValueError("issue_number must be a positive integer")


@dataclass(frozen=True, slots=True)
class IntakeId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("intake_id must be a UUID")

    def __str__(self) -> str:
        return str(self.value)


@dataclass(frozen=True, slots=True)
class DeliveryId:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or _SAFE_ID_RE.fullmatch(self.value) is None:
            raise InvalidValueError("delivery_id must match [A-Za-z0-9._:-]{1,128}")


@dataclass(frozen=True, slots=True)
class LabelName:
    value: str

    def __post_init__(self) -> None:
        ensure_label(self.value)


@dataclass(frozen=True, slots=True)
class CorrelationId:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or _SAFE_ID_RE.fullmatch(self.value) is None:
            raise InvalidValueError("correlation_id must match [A-Za-z0-9._:-]{1,128}")


@dataclass(frozen=True, slots=True)
class PayloadHash:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or _PAYLOAD_HASH_RE.fullmatch(self.value) is None:
            raise InvalidValueError("payload_hash must be sha256:<64 lowercase hex>")

    @classmethod
    def from_bytes(cls, raw: bytes) -> PayloadHash:
        return cls(f"sha256:{sha256(raw).hexdigest()}")


@dataclass(frozen=True, slots=True)
class RepositoryRef:
    repository_id: RepositoryId
    installation_id: InstallationId
    full_name: str
    default_branch: str

    def __post_init__(self) -> None:
        if not isinstance(self.full_name, str) or len(self.full_name) > 200:
            raise InvalidValueError("repository full_name must be at most 200 characters")
        if _FULL_NAME_RE.fullmatch(self.full_name) is None:
            raise InvalidValueError("repository full_name must look like owner/name")
        if not isinstance(self.default_branch, str) or not self.default_branch or len(self.default_branch) > 255:
            raise InvalidValueError("default_branch must be a non-empty string of at most 255 characters")
        if any(ord(ch) < 32 for ch in self.default_branch):
            raise InvalidValueError("default_branch must not contain control characters")


@dataclass(frozen=True, slots=True)
class IssueSnapshot:
    issue_id: IssueId
    number: IssueNumber
    title: str
    body: str
    author_login: str
    labels: tuple[str, ...]
    state: str
    html_url: str
    created_at: datetime
    updated_at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.title, str) or not 1 <= len(self.title) <= 1024:
            raise InvalidValueError("title must be a string of length 1..1024")
        if not isinstance(self.body, str) or len(self.body) > 65536:
            raise InvalidValueError("body must be a string of length 0..65536")
        if not isinstance(self.author_login, str) or not 1 <= len(self.author_login) <= 100:
            raise InvalidValueError("author_login must be a string of length 1..100")
        if not isinstance(self.labels, tuple) or len(self.labels) > 100:
            raise InvalidValueError("labels must be a tuple of at most 100 entries")
        for label in self.labels:
            ensure_label(label)
        if self.state not in ("open", "closed"):
            raise InvalidValueError("state must be 'open' or 'closed'")
        if not isinstance(self.html_url, str) or not 1 <= len(self.html_url) <= 2048:
            raise InvalidValueError("html_url must be a string of length 1..2048")
        ensure_aware_datetime(self.created_at, "created_at")
        ensure_aware_datetime(self.updated_at, "updated_at")

    def content_hash(self) -> PayloadHash:
        """Hash canonique du snapshot normalisé (contenu non fiable inclus)."""
        canonical = {
            "issueId": self.issue_id.value,
            "number": self.number.value,
            "title": self.title,
            "body": self.body,
            "authorLogin": self.author_login,
            "labels": list(self.labels),
            "state": self.state,
            "htmlUrl": self.html_url,
            "createdAt": self.created_at.isoformat(),
            "updatedAt": self.updated_at.isoformat(),
        }
        encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return PayloadHash.from_bytes(encoded)

    def to_persistence_dict(self) -> dict[str, object]:
        """Représentation JSON-compatible stockée dans `issue_snapshot`."""
        return {
            "issue_id": self.issue_id.value,
            "number": self.number.value,
            "title": self.title,
            "body": self.body,
            "author_login": self.author_login,
            "labels": list(self.labels),
            "state": self.state,
            "html_url": self.html_url,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
        }
