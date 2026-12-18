from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..domain.value_objects import (
    AgentArtifactType,
    AgentExternalReferenceKind,
    AgentName,
    AgentStatus,
)


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AgentIssueContext(_ContractModel):
    title: str = Field(default="", max_length=512)
    body: str = Field(default="", max_length=16000)
    labels: tuple[str, ...] = Field(default=(), max_length=50)
    html_url: str | None = Field(default=None, max_length=500)
    state: str | None = Field(default=None, max_length=32)
    repository_full_name: str | None = Field(default=None, max_length=200)
    untrusted: Literal[True] = True


class AgentWorkspaceContext(_ContractModel):
    workspace_id: UUID
    repository_id: int = Field(ge=1)
    branch_name: str = Field(min_length=1, max_length=200)
    base_commit_sha: str = Field(min_length=40, max_length=64)
    head_commit_sha: str | None = Field(default=None, min_length=40, max_length=64)
    base_branch: str = Field(default="main", min_length=1, max_length=200)


class AgentEvidenceInput(_ContractModel):
    """Preuve d'exécution bornée fournie en lecture seule aux agents Review/PR."""

    kind: Literal["TEST", "EVIDENCE"]
    external_id: str = Field(min_length=1, max_length=200)
    external_version: str = Field(min_length=1, max_length=200)
    content_hash: str = Field(min_length=1, max_length=128)
    source_context: str = Field(min_length=1, max_length=100)
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    outcome: Literal["PASS", "FAIL", "BLOCKED", "ERROR"] | None = None
    summary: str = Field(default="", max_length=500)


class AgentInvocationMetadata(_ContractModel):
    provider: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=128)
    prompt_version: str = Field(min_length=1, max_length=128)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)
    latency_ms: float = Field(default=0.0, ge=0.0)
    attempts: int = Field(default=1, ge=1)
    request_id: str | None = Field(default=None, max_length=256)


class AgentArtifactInput(_ContractModel):
    artifact_type: AgentArtifactType
    artifact_id: UUID
    version_id: UUID | None = None
    version: int = Field(ge=1)
    content_hash: str = Field(min_length=1, max_length=128)
    schema_version: int = Field(ge=1)
    status: str = Field(min_length=1, max_length=32)
    freshness: str = Field(min_length=1, max_length=32)
    approval_valid: bool = False
    usable: bool = False
    revision: int = Field(default=1, ge=1)
    content: dict[str, Any] | None = None


class AgentArtifactRef(_ContractModel):
    artifact_id: UUID
    version: int = Field(ge=1)
    content_hash: str = Field(min_length=1, max_length=128)
    schema_version: int = Field(ge=1)


class AgentArtifactProposal(_ContractModel):
    artifact_type: AgentArtifactType
    content: dict[str, Any]
    upstream_refs: tuple[AgentArtifactRef, ...] = ()


class AgentExternalReferenceProposal(_ContractModel):
    kind: AgentExternalReferenceKind
    external_id: str = Field(min_length=1, max_length=200)
    external_version: str = Field(min_length=1, max_length=200)
    content_hash: str = Field(min_length=1, max_length=128)
    source_context: str = Field(min_length=1, max_length=100)


class AgentTestResult(_ContractModel):
    passed: bool
    total: int = Field(ge=0)
    failed: int = Field(ge=0)
    commands: tuple[str, ...] = ()
    summary: str = Field(min_length=1, max_length=500)
    outcome: Literal["PASS", "FAIL", "BLOCKED", "ERROR"] | None = None


class AgentReviewFinding(_ContractModel):
    file: str | None = Field(default=None, max_length=300)
    line: int | None = Field(default=None, ge=1)
    severity: Literal["BLOCKER", "MAJOR", "MINOR", "INFO"]
    category: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=1000)
    blocking: bool
    file_path: str | None = Field(default=None, max_length=300)
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    description: str | None = Field(default=None, max_length=1000)
    recommendation: str | None = Field(default=None, max_length=1000)
    evidence: tuple[str, ...] = Field(default=(), max_length=50)


class AgentReviewReport(_ContractModel):
    conclusion: Literal["PASS", "CHANGES_REQUESTED"]
    summary: str = Field(min_length=1, max_length=1000)
    findings: tuple[AgentReviewFinding, ...] = ()
    status: Literal["APPROVED", "CHANGES_REQUESTED", "BLOCKED", "ERROR"] | None = None
    reviewed_commit_sha: str | None = Field(default=None, pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    evidence_refs: tuple[str, ...] = Field(default=(), max_length=200)

    @model_validator(mode="after")
    def _validate_status_conclusion(self) -> AgentReviewReport:
        if self.status == "APPROVED" and self.conclusion != "PASS":
            raise ValueError("APPROVED review requires PASS conclusion")
        if self.status == "CHANGES_REQUESTED" and self.conclusion != "CHANGES_REQUESTED":
            raise ValueError("CHANGES_REQUESTED review requires CHANGES_REQUESTED conclusion")
        return self


class AgentPullRequest(_ContractModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=16384)
    head_branch: str = Field(min_length=1, max_length=200)
    base_branch: str = Field(min_length=1, max_length=200)
    commit_sha: str = Field(min_length=1, max_length=128)
    simulated_number: int | None = Field(default=None, ge=1)
    simulated_url: str | None = Field(default=None, max_length=500)
    summary: str | None = Field(default=None, max_length=2000)
    repository_full_name: str | None = Field(default=None, max_length=200)
    issue_reference: str | None = Field(default=None, max_length=300)
    artifact_references: tuple[str, ...] = Field(default=(), max_length=200)
    task_references: tuple[str, ...] = Field(default=(), max_length=200)
    test_references: tuple[str, ...] = Field(default=(), max_length=200)
    evidence_references: tuple[str, ...] = Field(default=(), max_length=200)
    architecture_decisions: tuple[str, ...] = Field(default=(), max_length=100)


class AgentContext(_ContractModel):
    schema_version: Literal["1.0"] = "1.0"
    invocation_id: str = Field(min_length=1, max_length=256)
    workflow_run_id: UUID
    step_id: UUID
    step_name: str = Field(min_length=1, max_length=64)
    attempt: int = Field(ge=1)
    agent_name: AgentName
    scope_id: UUID
    correlation_id: str = Field(min_length=1, max_length=128)
    repository_id: int = Field(gt=0)
    issue_number: int = Field(gt=0)
    artifacts: tuple[AgentArtifactInput, ...] = ()
    issue: AgentIssueContext | None = None
    workspace: AgentWorkspaceContext | None = None
    workspace_diff: str | None = Field(default=None, max_length=250_000)
    evidence: tuple[AgentEvidenceInput, ...] = ()
    feedback: dict[str, Any] | None = None
    constraints: tuple[str, ...] = ("bounded_context", "read_only_inputs")
    locale: str = Field(default="fr", min_length=2, max_length=16)


class AgentResult(_ContractModel):
    schema_version: Literal["1.0"] = "1.0"
    agent_name: AgentName
    status: AgentStatus
    summary: str = Field(min_length=1, max_length=2000)
    artifacts: tuple[AgentArtifactProposal, ...] = ()
    external_references: tuple[AgentExternalReferenceProposal, ...] = ()
    test_result: AgentTestResult | None = None
    review_report: AgentReviewReport | None = None
    pull_request: AgentPullRequest | None = None
    questions: tuple[str, ...] = ()
    feedback: str | None = Field(default=None, max_length=2000)
    citations: tuple[AgentArtifactRef, ...] = ()
    confidence: Literal["LOW", "MEDIUM", "HIGH"] = "HIGH"
    error_code: str | None = Field(default=None, max_length=100)
    invocation: AgentInvocationMetadata | None = None

    @model_validator(mode="after")
    def _validate_contract_outputs(self) -> AgentResult:
        if self.status is not AgentStatus.OK:
            if (
                self.artifacts
                or self.external_references
                or self.test_result is not None
                or self.review_report is not None
                or self.pull_request is not None
            ):
                raise ValueError("non-OK agent result must not contain output artefacts or side effects")
            if self.status is AgentStatus.NEEDS_CLARIFICATION and not self.questions:
                raise ValueError("NEEDS_CLARIFICATION requires at least one question")
            return self
        artifact_types = [proposal.artifact_type for proposal in self.artifacts]
        external_kinds = [reference.kind for reference in self.external_references]
        agent = self.agent_name
        if agent is AgentName.PRODUCT:
            if artifact_types != [AgentArtifactType.PRD] or external_kinds or self.extra_outputs():
                raise ValueError("product agent must return exactly one PRD")
        elif agent is AgentName.SPECIFICATION:
            if artifact_types != [AgentArtifactType.FUNCTIONAL_SPECIFICATION] or external_kinds or self.extra_outputs():
                raise ValueError("specification agent must return exactly one FUNCTIONAL_SPECIFICATION")
        elif agent is AgentName.ARCHITECTURE:
            if (
                sorted(artifact_types)
                != sorted([AgentArtifactType.ARCHITECTURE_DOCUMENT, AgentArtifactType.TECHNICAL_SPECIFICATION])
                or external_kinds
                or self.extra_outputs()
            ):
                raise ValueError("architecture agent must return ARCHITECTURE_DOCUMENT and TECHNICAL_SPECIFICATION")
        elif agent is AgentName.PLANNING:
            if (
                artifact_types.count(AgentArtifactType.IMPLEMENTATION_PLAN) != 1
                or artifact_types.count(AgentArtifactType.TASK) < 1
                or any(
                    artifact_type not in (AgentArtifactType.IMPLEMENTATION_PLAN, AgentArtifactType.TASK)
                    for artifact_type in artifact_types
                )
                or external_kinds
                or self.extra_outputs()
            ):
                raise ValueError("planning agent must return one IMPLEMENTATION_PLAN and at least one TASK")
        elif agent is AgentName.CODING:
            if (
                AgentExternalReferenceKind.CODE_CHANGE not in external_kinds
                or any(kind is not AgentExternalReferenceKind.CODE_CHANGE for kind in external_kinds)
                or self.artifacts
                or self.extra_outputs()
            ):
                raise ValueError("coding agent must return CODE_CHANGE external reference only")
        elif agent is AgentName.TESTING:
            if (
                AgentExternalReferenceKind.TEST not in external_kinds
                or AgentExternalReferenceKind.EVIDENCE not in external_kinds
                or self.test_result is None
                or self.artifacts
                or self.review_report is not None
                or self.pull_request is not None
            ):
                raise ValueError("testing agent must return TEST/EVIDENCE references and test_result")
        elif agent is AgentName.REVIEW:
            if (
                self.review_report is None
                or self.artifacts
                or external_kinds
                or self.test_result is not None
                or self.pull_request is not None
            ):
                raise ValueError("review agent must return REVIEW_REPORT only")
        elif agent is AgentName.PR:
            if (
                self.pull_request is None
                or self.artifacts
                or external_kinds
                or self.test_result is not None
                or self.review_report is not None
            ):
                raise ValueError("pr agent must return Pull Request data only")
        return self

    def extra_outputs(self) -> bool:
        return self.test_result is not None or self.review_report is not None or self.pull_request is not None


class AgentInvocationError(Exception):
    """Erreur de contrat ou d'exécution d'un agent (sans effet de bord)."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "AGENT_INVOCATION_ERROR",
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable
