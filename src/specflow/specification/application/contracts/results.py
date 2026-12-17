from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class _ResultModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ScopeResult(_ResultModel):
    scope_id: UUID
    project_key: str
    change_key: str
    profile_key: str
    profile_version: int
    status: str
    created: bool = False


class ArtifactVersionResult(_ResultModel):
    artifact_id: UUID
    version_id: UUID
    version_number: int
    content_hash: str
    schema_version: int
    status: str
    freshness: str
    created: bool
    artifact_revision: int
    supersedes_version_id: UUID | None = None


class FindingModel(_ResultModel):
    code: str
    severity: str
    path: str
    message: str
    blocking: bool


class SemanticFindingModel(_ResultModel):
    code: str
    message: str
    severity: str = "INFO"


class SemanticAdvisoryModel(_ResultModel):
    available: bool
    findings: list[SemanticFindingModel] = Field(default_factory=list)
    model: str | None = None
    prompt_version: str | None = None
    input_hashes: list[str] = Field(default_factory=list)
    notes: str | None = None


class ValidationResultModel(_ResultModel):
    report_id: UUID
    artifact_id: UUID
    version_id: UUID
    version_number: int
    content_hash: str
    schema_version: int
    outcome: str
    promoted: bool
    findings: list[FindingModel]
    semantic_advisory: SemanticAdvisoryModel | None = None


class ApprovalResultModel(_ResultModel):
    outcome: str
    artifact_id: UUID
    version_id: UUID
    version_number: int | None = None
    approval_ref: str | None = None
    severity: str = "INFO"
    reason: str | None = None


class ExternalReferenceResult(_ResultModel):
    external_reference_id: UUID
    scope_id: UUID
    kind: str
    external_id: str
    external_version: str
    content_hash: str
    created: bool


class TraceLinkResult(_ResultModel):
    link_id: UUID
    scope_id: UUID
    status: str
    relation: str
    created: bool


class ApprovalBindingView(_ResultModel):
    approval_ref: str
    mode: str
    decision: str
    approver_id: str | None
    status: str
    valid_at_read: bool
    decided_at: str
    expires_at: str | None = None
    reason: str | None = None


class ArtifactVersionView(_ResultModel):
    artifact_id: UUID
    version_id: UUID
    version_number: int
    schema_version: int
    content_hash: str
    content_ref: str
    status: str
    freshness: str
    approval_valid: bool
    usable: bool
    supersedes_version_id: UUID | None = None
    stale_reason: str | None = None
    approval_binding: ApprovalBindingView | None = None
    approval_history_count: int = 0


class ArtifactView(_ResultModel):
    artifact_id: UUID
    scope_id: UUID
    artifact_type: str
    revision: int
    current_approved_version_id: UUID | None
    versions: list[ArtifactVersionView]


class ValidationReportView(_ResultModel):
    report_id: UUID
    target_ref: dict[str, Any]
    schema_version: int
    rule_set_version: str
    profile_version: str
    outcome: str
    findings: list[FindingModel]
    semantic_advisory: SemanticAdvisoryModel | None
    engine_version: str
    input_hashes: list[str]
    created_at: str


class RequirementCoverageView(_ResultModel):
    artifact_id: UUID
    version: int
    requirement_key: str
    covered: bool
    has_task: bool
    has_evidence: bool
    gaps: list[str]


class OrphanTaskView(_ResultModel):
    artifact_id: UUID
    version: int
    task_key: str


class TraceabilityMatrixView(_ResultModel):
    scope_id: UUID
    requirements: list[RequirementCoverageView]
    uncovered_requirements: list[RequirementCoverageView]
    orphan_tasks: list[OrphanTaskView]
    covered_count: int


class StaleArtifactView(_ResultModel):
    artifact_id: UUID
    version_id: UUID
    version_number: int
    artifact_type: str
    stale_since: str | None
    stale_reason: str | None
    stale_upstream_ref: dict[str, Any] | None


class ObsolescenceImpactView(_ResultModel):
    artifact_id: UUID
    version: int
    dependents: list[StaleArtifactView]


class ScopeConformanceView(_ResultModel):
    scope_id: UUID
    profile_key: str
    profile_version: int
    conformant: bool
    missing_required_types: list[str]
    unapproved_required_types: list[str]
