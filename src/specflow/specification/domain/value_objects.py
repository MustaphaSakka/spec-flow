from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .errors import InvalidValueError

_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_SAFE_KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_ELEMENT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*$")
_REQ_KEY_RE = re.compile(r"^REQ-[A-Z0-9-]+$")
_AC_KEY_RE = re.compile(r"^AC-[A-Z0-9-]+$")
_DECISION_KEY_RE = re.compile(r"^DECISION-[A-Z0-9-]+$")
_TASK_KEY_RE = re.compile(r"^TASK-[A-Z0-9-]+$")


class ArtifactType(StrEnum):
    PRD = "PRD"
    FUNCTIONAL_SPECIFICATION = "FUNCTIONAL_SPECIFICATION"
    TECHNICAL_SPECIFICATION = "TECHNICAL_SPECIFICATION"
    ARCHITECTURE_DOCUMENT = "ARCHITECTURE_DOCUMENT"
    IMPLEMENTATION_PLAN = "IMPLEMENTATION_PLAN"
    TASK = "TASK"
    VALIDATION_REPORT = "VALIDATION_REPORT"


class ArtifactStatus(StrEnum):
    DRAFT = "DRAFT"
    VALIDATED = "VALIDATED"
    APPROVED = "APPROVED"
    SUPERSEDED = "SUPERSEDED"


class Freshness(StrEnum):
    FRESH = "FRESH"
    STALE = "STALE"


class ApprovalMode(StrEnum):
    HUMAN = "HUMAN"
    POLICY_AUTO = "POLICY_AUTO"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class ApprovalDecisionOutcome(StrEnum):
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class ApprovalBindingStatus(StrEnum):
    VALID = "VALID"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"
    INVALIDATED = "INVALIDATED"


class ValidationOutcome(StrEnum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    NEEDS_REVIEW = "NEEDS_REVIEW"


class FindingSeverity(StrEnum):
    BLOCKING = "BLOCKING"
    WARNING = "WARNING"
    INFO = "INFO"


class ExternalReferenceKind(StrEnum):
    CODE_CHANGE = "CODE_CHANGE"
    TEST = "TEST"
    EVIDENCE = "EVIDENCE"


class TraceRelation(StrEnum):
    SPECIFIES = "SPECIFIES"
    IMPLEMENTS = "IMPLEMENTS"
    ADDRESSES = "ADDRESSES"
    DECOMPOSED_INTO = "DECOMPOSED_INTO"
    IMPLEMENTED_BY = "IMPLEMENTED_BY"
    VERIFIED_BY = "VERIFIED_BY"
    EVIDENCED_BY = "EVIDENCED_BY"
    DERIVES_FROM = "DERIVES_FROM"
    SUPERSEDES = "SUPERSEDES"


class TraceElementKind(StrEnum):
    REQUIREMENT = "REQUIREMENT"
    ACCEPTANCE_CRITERION = "ACCEPTANCE_CRITERION"
    ARCHITECTURE_DECISION = "ARCHITECTURE_DECISION"


class TraceNodeType(StrEnum):
    ARTIFACT = "ARTIFACT"
    ELEMENT = "ELEMENT"
    EXTERNAL_REFERENCE = "EXTERNAL_REFERENCE"


class ActorKind(StrEnum):
    AGENT = "AGENT"
    HUMAN = "HUMAN"
    SYSTEM = "SYSTEM"


def ensure_aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidValueError(f"{field} must be a timezone-aware datetime")
    return value


def _non_empty_str(value: object, field: str, *, max_length: int = 200) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_length:
        raise InvalidValueError(f"{field} must be a non-empty string of at most {max_length} characters")
    if any(ord(ch) < 32 for ch in value):
        raise InvalidValueError(f"{field} must not contain control characters")
    return value


@dataclass(frozen=True, slots=True)
class ScopeId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("scope_id must be a UUID")


@dataclass(frozen=True, slots=True)
class ArtifactId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("artifact_id must be a UUID")


@dataclass(frozen=True, slots=True)
class ArtifactVersionId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("artifact_version_id must be a UUID")


@dataclass(frozen=True, slots=True)
class ValidationReportId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("validation_report_id must be a UUID")


@dataclass(frozen=True, slots=True)
class ExternalReferenceId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("external_reference_id must be a UUID")


@dataclass(frozen=True, slots=True)
class TraceLinkId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("trace_link_id must be a UUID")


@dataclass(frozen=True, slots=True)
class SchemaVersion:
    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value <= 0:
            raise InvalidValueError("schema_version must be a positive integer")


@dataclass(frozen=True, slots=True)
class ContentHash:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or _HASH_RE.fullmatch(self.value) is None:
            raise InvalidValueError("content_hash must be sha256:<64 lowercase hex>")


@dataclass(frozen=True, slots=True)
class ElementKey:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or _ELEMENT_KEY_RE.fullmatch(self.value) is None:
            raise InvalidValueError("element_key must be an uppercase stable key such as REQ-001")


def require_key_pattern(value: str, pattern: re.Pattern[str], field: str) -> str:
    if not isinstance(value, str) or pattern.fullmatch(value) is None:
        raise InvalidValueError(f"{field} has invalid format")
    return value


def is_requirement_key(value: str) -> bool:
    return bool(_REQ_KEY_RE.fullmatch(value))


def is_acceptance_criterion_key(value: str) -> bool:
    return bool(_AC_KEY_RE.fullmatch(value))


def is_architecture_decision_key(value: str) -> bool:
    return bool(_DECISION_KEY_RE.fullmatch(value))


def is_task_key(value: str) -> bool:
    return bool(_TASK_KEY_RE.fullmatch(value))


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    artifact_id: ArtifactId
    version: int
    content_hash: ContentHash
    schema_version: SchemaVersion

    def __post_init__(self) -> None:
        if isinstance(self.version, bool) or not isinstance(self.version, int) or self.version <= 0:
            raise InvalidValueError("version must be a positive integer")
        if not isinstance(self.artifact_id, ArtifactId):
            raise InvalidValueError("artifact_id must be an ArtifactId")
        if not isinstance(self.content_hash, ContentHash):
            raise InvalidValueError("content_hash must be a ContentHash")
        if not isinstance(self.schema_version, SchemaVersion):
            raise InvalidValueError("schema_version must be a SchemaVersion")

    def key(self) -> str:
        return f"{self.artifact_id.value}:{self.version}:{self.content_hash.value}:{self.schema_version.value}"


@dataclass(frozen=True, slots=True)
class Actor:
    kind: ActorKind
    role: str
    actor_id: str
    agent_version: str | None = None
    invocation_id: str | None = None
    prompt_version: str | None = None
    model: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ActorKind):
            raise InvalidValueError("actor kind is invalid")
        _non_empty_str(self.role, "role", max_length=100)
        _non_empty_str(self.actor_id, "actor_id", max_length=128)
        if self.kind is ActorKind.AGENT:
            _non_empty_str(self.agent_version, "agent_version", max_length=64)
            _non_empty_str(self.invocation_id, "invocation_id", max_length=128)
        for optional_field, value in (
            ("agent_version", self.agent_version),
            ("invocation_id", self.invocation_id),
            ("prompt_version", self.prompt_version),
            ("model", self.model),
        ):
            if value is not None:
                _non_empty_str(value, optional_field, max_length=128)


@dataclass(frozen=True, slots=True)
class Provenance:
    origin: ActorKind
    actor_id: str
    created_at: datetime
    agent_role: str | None = None
    agent_version: str | None = None
    invocation_id: str | None = None
    prompt_version: str | None = None
    model: str | None = None
    workflow_run_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.origin, ActorKind):
            raise InvalidValueError("provenance origin is invalid")
        _non_empty_str(self.actor_id, "actor_id", max_length=128)
        ensure_aware(self.created_at, "created_at")
        if self.origin is ActorKind.AGENT:
            _non_empty_str(self.agent_role, "agent_role", max_length=100)
            _non_empty_str(self.agent_version, "agent_version", max_length=64)
            _non_empty_str(self.invocation_id, "invocation_id", max_length=128)
        for field, value in (
            ("agent_role", self.agent_role),
            ("agent_version", self.agent_version),
            ("invocation_id", self.invocation_id),
            ("prompt_version", self.prompt_version),
            ("model", self.model),
            ("workflow_run_id", self.workflow_run_id),
        ):
            if value is not None:
                _non_empty_str(value, field, max_length=128)

    @classmethod
    def from_actor(cls, actor: Actor, created_at: datetime, workflow_run_id: str | None = None) -> Provenance:
        return cls(
            origin=actor.kind,
            actor_id=actor.actor_id,
            created_at=created_at,
            agent_role=actor.role if actor.kind is ActorKind.AGENT else None,
            agent_version=actor.agent_version,
            invocation_id=actor.invocation_id,
            prompt_version=actor.prompt_version,
            model=actor.model,
            workflow_run_id=workflow_run_id,
        )


@dataclass(frozen=True, slots=True)
class ExternalRef:
    kind: ExternalReferenceKind
    external_id: str
    external_version: str
    content_hash: ContentHash

    def __post_init__(self) -> None:
        if not isinstance(self.kind, ExternalReferenceKind):
            raise InvalidValueError("external reference kind is invalid")
        _non_empty_str(self.external_id, "external_id", max_length=200)
        _non_empty_str(self.external_version, "external_version", max_length=200)
        if not isinstance(self.content_hash, ContentHash):
            raise InvalidValueError("content_hash must be a ContentHash")

    def key(self) -> str:
        return f"{self.kind.value}:{self.external_id}:{self.external_version}"


@dataclass(frozen=True, slots=True)
class TraceNodeRef:
    node_type: TraceNodeType
    artifact_ref: ArtifactRef | None = None
    element_kind: TraceElementKind | None = None
    element_key: ElementKey | None = None
    external_reference_id: ExternalReferenceId | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.node_type, TraceNodeType):
            raise InvalidValueError("trace node type is invalid")
        if self.node_type is TraceNodeType.ARTIFACT:
            if self.artifact_ref is None or self.element_kind is not None or self.element_key is not None:
                raise InvalidValueError("artifact trace node requires only artifact_ref")
            if self.external_reference_id is not None:
                raise InvalidValueError("artifact trace node cannot reference external_reference_id")
        elif self.node_type is TraceNodeType.ELEMENT:
            if self.artifact_ref is None or self.element_kind is None or self.element_key is None:
                raise InvalidValueError("element trace node requires artifact_ref, element_kind and element_key")
            if self.external_reference_id is not None:
                raise InvalidValueError("element trace node cannot reference external_reference_id")
        elif self.node_type is TraceNodeType.EXTERNAL_REFERENCE:
            if self.external_reference_id is None or self.artifact_ref is not None:
                raise InvalidValueError("external trace node requires only external_reference_id")
            if self.element_kind is not None or self.element_key is not None:
                raise InvalidValueError("external trace node cannot contain element fields")

    def canonical_key(self) -> str:
        if self.node_type is TraceNodeType.ARTIFACT:
            assert self.artifact_ref is not None
            return f"artifact:{self.artifact_ref.key()}"
        if self.node_type is TraceNodeType.ELEMENT:
            assert self.artifact_ref is not None and self.element_kind is not None and self.element_key is not None
            return f"element:{self.artifact_ref.key()}:{self.element_kind.value}:{self.element_key.value}"
        assert self.external_reference_id is not None
        return f"external:{self.external_reference_id.value}"


def safe_identifier(value: str, field: str) -> str:
    if not isinstance(value, str) or _SAFE_KEY_RE.fullmatch(value) is None:
        raise InvalidValueError(f"{field} must be a safe identifier")
    return value


def idempotency_key(value: str, field: str = "idempotency_key") -> str:
    return safe_identifier(value, field)
