from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from ..domain.value_objects import SandboxExecutionPolicy, TestCommandDefinition
from .contracts import ReviewReportView, SandboxExecutionRequest, SandboxExecutionResult, TestRunResult


@dataclass(frozen=True, slots=True)
class WorkspaceExecutionTarget:
    workspace_id: UUID
    workflow_run_id: UUID
    branch_name: str
    base_commit_sha: str
    head_commit_sha: str
    workspace_host_path: Path
    clean: bool
    status: str


class WorkspaceExecutionPort(Protocol):
    def get_execution_target(self, workspace_id: UUID) -> WorkspaceExecutionTarget | None: ...


class SandboxPort(Protocol):
    def execute(self, request: SandboxExecutionRequest) -> SandboxExecutionResult: ...


class QualityReviewLogger(Protocol):
    def info(self, event: str, **fields: object) -> None: ...
    def warning(self, event: str, **fields: object) -> None: ...
    def error(self, event: str, **fields: object) -> None: ...


class QualityReviewMetrics(Protocol):
    def increment(self, name: str, value: int = 1) -> None: ...
    def observe_seconds(self, name: str, seconds: float) -> None: ...


class NullQualityLogger:
    def info(self, event: str, **fields: object) -> None:
        del event, fields

    def warning(self, event: str, **fields: object) -> None:
        del event, fields

    def error(self, event: str, **fields: object) -> None:
        del event, fields


class NoOpQualityMetrics:
    def increment(self, name: str, value: int = 1) -> None:
        del name, value

    def observe_seconds(self, name: str, seconds: float) -> None:
        del name, seconds


class QualityReviewUnitOfWork(Protocol):
    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

    def get_test_run_by_idempotency(self, idempotency_key: str) -> TestRunResult | None: ...
    def get_test_run_by_id(self, run_id: UUID) -> TestRunResult | None: ...
    def list_test_runs(self, workflow_run_id: UUID) -> list[TestRunResult]: ...
    def save_test_run(
        self, result: TestRunResult, *, idempotency_key: str, policy_version: str, bundle: dict[str, Any]
    ) -> None: ...
    def get_review_report(
        self, workflow_run_id: UUID, workflow_step_id: UUID, attempt: int
    ) -> ReviewReportView | None: ...
    def insert_review_report(self, report: ReviewReportView) -> None: ...
    def list_review_reports(self, workflow_run_id: UUID) -> list[ReviewReportView]: ...
    def find_latest_approved_review_report(
        self, workflow_run_id: UUID, commit_sha: str | None = None
    ) -> ReviewReportView | None: ...


class QualityReviewUnitOfWorkFactory(Protocol):
    def create(self) -> QualityReviewUnitOfWork: ...


@dataclass(frozen=True, slots=True)
class QualityReviewServiceConfig:
    policy: SandboxExecutionPolicy
    max_excerpt_chars: int = 4000

    def __post_init__(self) -> None:
        if self.max_excerpt_chars <= 0:
            raise ValueError("max_excerpt_chars must be positive")


__all__ = [
    "QualityReviewLogger",
    "QualityReviewMetrics",
    "QualityReviewServiceConfig",
    "QualityReviewUnitOfWork",
    "QualityReviewUnitOfWorkFactory",
    "SandboxPort",
    "Sequence",
    "TestCommandDefinition",
    "WorkspaceExecutionPort",
    "WorkspaceExecutionTarget",
    "datetime",
]
