from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CodingAction = Literal[
    "list_files",
    "read_file",
    "search_text",
    "write_file",
    "create_file",
    "commit",
    "run_command",
    "finish",
]


class _ExecutionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CodingActionOutput(_ExecutionOutput):
    action: CodingAction
    path: str | None = Field(default=None, max_length=500)
    query: str | None = Field(default=None, max_length=200)
    content: str | None = Field(default=None, max_length=200_000)
    message: str | None = Field(default=None, max_length=2000)
    task_keys: list[str] = Field(default_factory=list, max_length=100)
    command_id: str | None = Field(default=None, max_length=64)
    summary: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_action_fields(self) -> CodingActionOutput:
        if self.action in ("read_file", "write_file", "create_file") and not self.path:
            raise ValueError(f"action {self.action} requires path")
        if self.action in ("write_file", "create_file") and self.content is None:
            raise ValueError(f"action {self.action} requires content")
        if self.action == "search_text" and not self.query:
            raise ValueError("action search_text requires query")
        if self.action == "commit" and not self.message:
            raise ValueError("action commit requires message")
        if self.action == "run_command" and not self.command_id:
            raise ValueError("action run_command requires command_id")
        if self.action == "finish" and not self.summary:
            raise ValueError("action finish requires summary")
        return self


class TestingPlanOutput(_ExecutionOutput):
    command_ids: list[str] = Field(min_length=1, max_length=10)
    rationale: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _validate_commands(self) -> TestingPlanOutput:
        if any(not item.strip() or len(item) > 64 for item in self.command_ids):
            raise ValueError("command_ids must be non-empty identifiers")
        if len(set(self.command_ids)) != len(self.command_ids):
            raise ValueError("command_ids must not contain duplicates")
        return self


class TestingAnalysisOutput(_ExecutionOutput):
    summary: str = Field(min_length=1, max_length=2000)
    failure_category: Literal["CODE", "ENVIRONMENT", "UNCLEAR"] = "UNCLEAR"
    recommendations: list[str] = Field(default_factory=list, max_length=20)


ReviewStatus = Literal["APPROVED", "CHANGES_REQUESTED", "BLOCKED", "ERROR"]
SeverityLevel = Literal["BLOCKER", "MAJOR", "MINOR", "INFO"]


class ReviewFindingOutput(_ExecutionOutput):
    severity: SeverityLevel
    category: str = Field(min_length=1, max_length=100)
    file_path: str | None = Field(default=None, max_length=300)
    line_start: int | None = Field(default=None, ge=1)
    line_end: int | None = Field(default=None, ge=1)
    description: str = Field(min_length=1, max_length=1000)
    recommendation: str = Field(min_length=1, max_length=1000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=50)
    blocking: bool

    @model_validator(mode="after")
    def _validate_lines(self) -> ReviewFindingOutput:
        if self.line_start is not None and self.line_end is not None and self.line_end < self.line_start:
            raise ValueError("line_end must be greater than or equal to line_start")
        return self


class ReviewReportOutput(_ExecutionOutput):
    status: ReviewStatus
    summary: str = Field(min_length=1, max_length=2000)
    reviewed_commit_sha: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    findings: list[ReviewFindingOutput] = Field(default_factory=list, max_length=200)
    evidence_refs: list[str] = Field(default_factory=list, max_length=200)
    confidence: Literal["LOW", "MEDIUM", "HIGH"] = "HIGH"

    @model_validator(mode="after")
    def _validate_review_consistency(self) -> ReviewReportOutput:
        has_blocking = any(item.blocking or item.severity == "BLOCKER" for item in self.findings)
        if self.status == "APPROVED" and (has_blocking or self.findings):
            raise ValueError("APPROVED review must not contain findings")
        if self.status == "APPROVED" and not self.evidence_refs:
            raise ValueError("APPROVED review requires evidence_refs")
        if self.status == "CHANGES_REQUESTED" and not has_blocking:
            raise ValueError("CHANGES_REQUESTED review requires at least one blocking finding")
        return self


class PullRequestProposalOutput(_ExecutionOutput):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=16000)
    head_branch: str = Field(min_length=1, max_length=200)
    base_branch: str = Field(min_length=1, max_length=200)
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    summary: str = Field(min_length=1, max_length=2000)
    issue_reference: str = Field(min_length=1, max_length=300)
    artifact_references: list[str] = Field(min_length=1, max_length=200)
    task_references: list[str] = Field(min_length=1, max_length=200)
    test_references: list[str] = Field(min_length=1, max_length=200)
    evidence_references: list[str] = Field(min_length=1, max_length=200)
    architecture_decisions: list[str] = Field(default_factory=list, max_length=100)
    confidence: Literal["LOW", "MEDIUM", "HIGH"] = "HIGH"

    @model_validator(mode="after")
    def _validate_proposal(self) -> PullRequestProposalOutput:
        if self.head_branch == self.base_branch:
            raise ValueError("source branch must differ from base branch")
        if any(
            not item.strip() or len(item) > 300
            for group in (
                self.artifact_references,
                self.task_references,
                self.test_references,
                self.evidence_references,
                self.architecture_decisions,
            )
            for item in group
        ):
            raise ValueError("proposal reference entries must be non-empty bounded strings")
        return self
