from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime

from .errors import InvalidTransitionError, InvalidValueError, InvariantViolationError
from .value_objects import (
    ApprovalBindingStatus,
    ApprovalDecisionOutcome,
    ApprovalMode,
    ArtifactId,
    ArtifactRef,
    ArtifactStatus,
    ArtifactType,
    ArtifactVersionId,
    ContentHash,
    Freshness,
    Provenance,
    SchemaVersion,
    ScopeId,
    ValidationReportId,
    ensure_aware,
    safe_identifier,
)


@dataclass(slots=True)
class SpecificationScope:
    id: ScopeId
    project_key: str
    change_key: str
    profile_key: str
    profile_version: int
    created_at: datetime
    status: str = "ACTIVE"
    trace_revision: int = 0

    def __post_init__(self) -> None:
        safe_identifier(self.project_key, "project_key")
        safe_identifier(self.change_key, "change_key")
        safe_identifier(self.profile_key, "profile_key")
        if self.profile_version <= 0:
            raise InvalidValueError("profile_version must be positive")
        if self.status not in ("ACTIVE", "CLOSED"):
            raise InvalidValueError("scope status must be ACTIVE or CLOSED")
        if self.trace_revision < 0:
            raise InvalidValueError("trace_revision must be non-negative")
        ensure_aware(self.created_at, "created_at")

    def bump_trace_revision(self) -> None:
        self.trace_revision += 1


@dataclass(frozen=True, slots=True)
class ApprovalBinding:
    approval_ref: str
    mode: ApprovalMode
    decision: ApprovalDecisionOutcome
    content_hash: ContentHash
    schema_version: SchemaVersion
    decided_at: datetime
    approver_id: str | None = None
    expires_at: datetime | None = None
    status: ApprovalBindingStatus = ApprovalBindingStatus.VALID
    invalidated_at: datetime | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        safe_identifier(self.approval_ref, "approval_ref")
        if not isinstance(self.mode, ApprovalMode) or self.mode is ApprovalMode.NOT_APPLICABLE:
            raise InvalidValueError("approval binding mode must be HUMAN or POLICY_AUTO")
        if not isinstance(self.decision, ApprovalDecisionOutcome):
            raise InvalidValueError("approval decision is invalid")
        if not isinstance(self.content_hash, ContentHash):
            raise InvalidValueError("content_hash must be a ContentHash")
        if not isinstance(self.schema_version, SchemaVersion):
            raise InvalidValueError("schema_version must be a SchemaVersion")
        ensure_aware(self.decided_at, "decided_at")
        if self.expires_at is not None:
            ensure_aware(self.expires_at, "expires_at")
        if self.invalidated_at is not None:
            ensure_aware(self.invalidated_at, "invalidated_at")
        if self.reason is not None and (
            not isinstance(self.reason, str) or not self.reason.strip() or len(self.reason) > 500
        ):
            raise InvalidValueError("reason must be a non-empty string of at most 500 characters")
        if self.mode is ApprovalMode.HUMAN:
            if self.approver_id is None or not self.approver_id.strip():
                raise InvalidValueError("human approval requires approver_id")
        elif self.approver_id is not None:
            raise InvalidValueError("policy auto-approval must not carry an approver_id")
        if self.status is ApprovalBindingStatus.VALID:
            if self.decision is not ApprovalDecisionOutcome.APPROVED:
                raise InvalidValueError("a valid binding must record an approval")
            if self.invalidated_at is not None or self.reason is not None:
                raise InvalidValueError("a valid binding cannot carry invalidation metadata")

    def is_valid_at(self, now: datetime) -> bool:
        ensure_aware(now, "now")
        if self.status is not ApprovalBindingStatus.VALID:
            return False
        if self.decision is not ApprovalDecisionOutcome.APPROVED:
            return False
        if self.expires_at is not None and now > self.expires_at:
            return False
        return True

    def with_status(self, status: ApprovalBindingStatus, at: datetime, reason: str) -> ApprovalBinding:
        if status is ApprovalBindingStatus.VALID:
            raise InvalidTransitionError("cannot revert a binding to VALID")
        if self.status is not ApprovalBindingStatus.VALID:
            if self.status is status:
                return self
            raise InvalidTransitionError("approval binding is already terminal")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise InvalidValueError("invalidation reason must be a non-empty string of at most 500 characters")
        return replace(self, status=status, invalidated_at=at, reason=reason)


@dataclass(slots=True)
class ArtifactVersion:
    id: ArtifactVersionId
    version_number: int
    schema_version: SchemaVersion
    content_hash: ContentHash
    content_ref: str
    provenance: Provenance
    status: ArtifactStatus
    created_at: datetime
    freshness: Freshness = Freshness.FRESH
    supersedes_version_id: ArtifactVersionId | None = None
    upstream_refs: tuple[ArtifactRef, ...] = ()
    approval_bindings: list[ApprovalBinding] = field(default_factory=list)
    latest_validation_report_id: ValidationReportId | None = None
    validated_at: datetime | None = None
    approved_at: datetime | None = None
    superseded_at: datetime | None = None
    stale_since: datetime | None = None
    stale_reason: str | None = None
    stale_upstream_ref: ArtifactRef | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, ArtifactVersionId):
            raise InvalidValueError("version id must be an ArtifactVersionId")
        if (
            isinstance(self.version_number, bool)
            or not isinstance(self.version_number, int)
            or self.version_number <= 0
        ):
            raise InvalidValueError("version_number must be positive")
        if not isinstance(self.schema_version, SchemaVersion):
            raise InvalidValueError("schema_version must be a SchemaVersion")
        if not isinstance(self.content_hash, ContentHash):
            raise InvalidValueError("content_hash must be a ContentHash")
        if not isinstance(self.content_ref, str) or not self.content_ref.strip():
            raise InvalidValueError("content_ref must be non-empty")
        if not isinstance(self.provenance, Provenance):
            raise InvalidValueError("provenance must be a Provenance")
        if not isinstance(self.status, ArtifactStatus) or not isinstance(self.freshness, Freshness):
            raise InvalidValueError("status/freshness are invalid")
        ensure_aware(self.created_at, "created_at")
        for name, value in (
            ("validated_at", self.validated_at),
            ("approved_at", self.approved_at),
            ("superseded_at", self.superseded_at),
            ("stale_since", self.stale_since),
        ):
            if value is not None:
                ensure_aware(value, name)
        if len(set(self.upstream_refs)) != len(self.upstream_refs):
            raise InvalidValueError("upstream_refs must not contain duplicates")
        if self.freshness is Freshness.STALE and (self.stale_since is None or self.stale_reason is None):
            raise InvalidValueError("stale versions require stale_since and stale_reason")

    @property
    def approval_binding(self) -> ApprovalBinding | None:
        return self.approval_bindings[-1] if self.approval_bindings else None

    def approval_valid_at(self, now: datetime) -> bool:
        binding = self.approval_binding
        return bool(
            self.status is ArtifactStatus.APPROVED
            and self.freshness is Freshness.FRESH
            and binding is not None
            and binding.is_valid_at(now)
        )

    def is_usable_at(self, now: datetime) -> bool:
        return self.approval_valid_at(now)

    def is_dependency_satisfied_at(self, now: datetime) -> bool:
        return (
            self.status is ArtifactStatus.APPROVED and self.freshness is Freshness.FRESH and self.approval_valid_at(now)
        )


@dataclass(slots=True)
class Artifact:
    id: ArtifactId
    scope_id: ScopeId
    artifact_type: ArtifactType
    versions: list[ArtifactVersion]
    created_at: datetime
    updated_at: datetime
    revision: int = 1
    current_approved_version_id: ArtifactVersionId | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, ArtifactId):
            raise InvalidValueError("id must be an ArtifactId")
        if not isinstance(self.scope_id, ScopeId):
            raise InvalidValueError("scope_id must be a ScopeId")
        if not isinstance(self.artifact_type, ArtifactType):
            raise InvalidValueError("artifact_type is invalid")
        ensure_aware(self.created_at, "created_at")
        ensure_aware(self.updated_at, "updated_at")
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision <= 0:
            raise InvalidValueError("revision must be positive")
        numbers = [version.version_number for version in self.versions]
        if len(numbers) != len(set(numbers)):
            raise InvariantViolationError("version numbers must be unique per artifact")
        hashes = [version.content_hash for version in self.versions]
        if len(hashes) != len(set(hashes)):
            raise InvariantViolationError("content hashes must be unique per artifact")

    @classmethod
    def create(
        cls,
        *,
        artifact_id: ArtifactId,
        scope_id: ScopeId,
        artifact_type: ArtifactType,
        version_id: ArtifactVersionId,
        schema_version: SchemaVersion,
        content_hash: ContentHash,
        content_ref: str,
        provenance: Provenance,
        created_at: datetime,
        upstream_refs: tuple[ArtifactRef, ...] = (),
    ) -> Artifact:
        version = ArtifactVersion(
            id=version_id,
            version_number=1,
            schema_version=schema_version,
            content_hash=content_hash,
            content_ref=content_ref,
            provenance=provenance,
            status=ArtifactStatus.DRAFT,
            created_at=created_at,
            upstream_refs=upstream_refs,
        )
        return cls(
            id=artifact_id,
            scope_id=scope_id,
            artifact_type=artifact_type,
            versions=[version],
            created_at=created_at,
            updated_at=created_at,
            revision=1,
        )

    def find_version(self, version_id: ArtifactVersionId) -> ArtifactVersion:
        for version in self.versions:
            if version.id == version_id:
                return version
        raise InvalidValueError("unknown artifact version")

    def find_version_by_number(self, version_number: int) -> ArtifactVersion:
        for version in self.versions:
            if version.version_number == version_number:
                return version
        raise InvalidValueError("unknown artifact version number")

    def find_version_by_hash(self, content_hash: ContentHash) -> ArtifactVersion | None:
        for version in self.versions:
            if version.content_hash == content_hash:
                return version
        return None

    @property
    def latest_version(self) -> ArtifactVersion:
        return max(self.versions, key=lambda version: version.version_number)

    @property
    def current_approved_version(self) -> ArtifactVersion | None:
        if self.current_approved_version_id is None:
            return None
        try:
            return self.find_version(self.current_approved_version_id)
        except InvalidValueError:  # pragma: no cover - defensive
            return None

    def _touch(self, at: datetime) -> None:
        ensure_aware(at, "now")
        self.updated_at = at
        self.revision += 1

    def add_version(
        self,
        *,
        version_id: ArtifactVersionId,
        schema_version: SchemaVersion,
        content_hash: ContentHash,
        content_ref: str,
        provenance: Provenance,
        upstream_refs: tuple[ArtifactRef, ...],
        created_at: datetime,
        supersedes_version_id: ArtifactVersionId | None = None,
    ) -> ArtifactVersion:
        if self.find_version_by_hash(content_hash) is not None:
            raise InvariantViolationError("identical content already exists as another version")
        latest = self.latest_version
        if supersedes_version_id is not None and supersedes_version_id != latest.id:
            raise InvariantViolationError("a new version must supersede the latest existing version")
        number = latest.version_number + 1
        version = ArtifactVersion(
            id=version_id,
            version_number=number,
            schema_version=schema_version,
            content_hash=content_hash,
            content_ref=content_ref,
            provenance=provenance,
            status=ArtifactStatus.DRAFT,
            created_at=created_at,
            supersedes_version_id=supersedes_version_id or latest.id,
            upstream_refs=upstream_refs,
        )
        self.versions.append(version)
        self._touch(created_at)
        return version

    def mark_validated(
        self,
        version_id: ArtifactVersionId,
        report_id: ValidationReportId,
        at: datetime,
    ) -> None:
        version = self.find_version(version_id)
        if version.status is not ArtifactStatus.DRAFT:
            raise InvalidTransitionError("only a DRAFT version can become VALIDATED")
        version.status = ArtifactStatus.VALIDATED
        version.validated_at = at
        version.latest_validation_report_id = report_id
        self._touch(at)

    def approve(
        self,
        version_id: ArtifactVersionId,
        binding: ApprovalBinding,
        at: datetime,
    ) -> ArtifactVersionId | None:
        version = self.find_version(version_id)
        if version.status is not ArtifactStatus.VALIDATED:
            raise InvalidTransitionError("only a VALIDATED version can become APPROVED")
        if binding.content_hash != version.content_hash or binding.schema_version != version.schema_version:
            raise InvalidTransitionError("approval binding does not match version content hash and schema")
        if (
            binding.decision is not ApprovalDecisionOutcome.APPROVED
            or binding.status is not ApprovalBindingStatus.VALID
        ):
            raise InvalidTransitionError("approval requires a valid positive decision")
        if version.freshness is not Freshness.FRESH:
            raise InvalidTransitionError("a stale version cannot be approved")
        version.approval_bindings.append(binding)
        version.status = ArtifactStatus.APPROVED
        version.approved_at = at
        superseded_id: ArtifactVersionId | None = None
        if self.current_approved_version_id is not None and self.current_approved_version_id != version_id:
            previous = self.find_version(self.current_approved_version_id)
            if previous.status is not ArtifactStatus.APPROVED:
                raise InvariantViolationError("current approved version is not APPROVED")
            previous.status = ArtifactStatus.SUPERSEDED
            previous.superseded_at = at
            superseded_id = previous.id
        self.current_approved_version_id = version_id
        self._touch(at)
        return superseded_id

    def record_approval_decision(
        self,
        version_id: ArtifactVersionId,
        binding: ApprovalBinding,
        at: datetime,
    ) -> None:
        """Enregistre une décision non positive (rejet/expiration) sans changer le cycle de vie."""
        version = self.find_version(version_id)
        if version.status not in (ArtifactStatus.VALIDATED, ArtifactStatus.APPROVED):
            raise InvalidTransitionError("decisions can only be recorded on VALIDATED/APPROVED versions")
        if binding.content_hash != version.content_hash or binding.schema_version != version.schema_version:
            raise InvalidTransitionError("approval decision does not match version content hash and schema")
        version.approval_bindings.append(binding)
        self._touch(at)

    def invalidate_binding(
        self,
        version_id: ArtifactVersionId,
        status: ApprovalBindingStatus,
        at: datetime,
        reason: str,
    ) -> ApprovalBinding:
        version = self.find_version(version_id)
        current = version.approval_binding
        if current is None:
            raise InvalidTransitionError("version has no approval binding to invalidate")
        updated = current.with_status(status, at, reason)
        if updated is not current:
            version.approval_bindings[-1] = updated
            self._touch(at)
        return updated

    def mark_version_stale(
        self,
        version_id: ArtifactVersionId,
        *,
        reason: str,
        upstream_ref: ArtifactRef,
        at: datetime,
    ) -> bool:
        version = self.find_version(version_id)
        if version.freshness is Freshness.STALE:
            return False
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise InvalidValueError("stale reason must be a non-empty string of at most 500 characters")
        version.freshness = Freshness.STALE
        version.stale_since = at
        version.stale_reason = reason
        version.stale_upstream_ref = upstream_ref
        self._touch(at)
        return True

    def version_ref(self, version_id: ArtifactVersionId) -> ArtifactRef:
        version = self.find_version(version_id)
        return ArtifactRef(
            artifact_id=self.id,
            version=version.version_number,
            content_hash=version.content_hash,
            schema_version=version.schema_version,
        )

    def dependents_on(self, upstream_ref: ArtifactRef) -> list[ArtifactVersion]:
        matches: list[ArtifactVersion] = []
        for version in self.versions:
            if upstream_ref in version.upstream_refs and version.freshness is Freshness.FRESH:
                matches.append(version)
        return matches
