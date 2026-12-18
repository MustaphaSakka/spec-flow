from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ..domain.value_objects import SandboxRunStatus, TestOutcome


class _ContractModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SandboxExecutionRequest(_ContractModel):
    execution_id: UUID
    workflow_run_id: UUID
    workspace_id: UUID
    workspace_host_path: Path
    workspace_read_only: bool
    commit_sha: str = Field(pattern=r"^[0-9a-f]{40}([0-9a-f]{24})?$")
    command_id: str
    program: str
    args: tuple[str, ...]
    working_directory: str
    timeout_seconds: float = Field(gt=0)
    environment: tuple[tuple[str, str], ...] = ()
    network_enabled: bool = False


class SandboxExecutionResult(_ContractModel):
    execution_id: UUID
    status: SandboxRunStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = Field(default=0, ge=0)
    timed_out: bool = False
    resource_limited: bool = False
    output_truncated: bool = False
    error_code: str | None = None


class TestRunResult(_ContractModel):
    run_id: UUID
    workflow_run_id: UUID
    workspace_id: UUID
    commit_sha: str
    command_id: str
    outcome: TestOutcome
    exit_code: int | None
    duration_ms: int
    tests_total: int | None
    tests_passed: int | None
    tests_failed: int | None
    tests_skipped: int | None
    summary: str
    stdout_excerpt: str
    stderr_excerpt: str
    error_code: str | None
    evidence_bundle_id: UUID
    test_external_id: str
    test_content_hash: str
    evidence_external_id: str
    evidence_content_hash: str
    created_at: datetime
    created: bool = True


class TestCommandDescriptor(_ContractModel):
    command_id: str
    description: str
    allowed_roles: tuple[str, ...]
    timeout_seconds: float


class EvidenceBundleView(_ContractModel):
    id: UUID
    test_run_id: UUID
    workflow_run_id: UUID
    commit_sha: str
    bundle_hash: str
    bundle: dict[str, Any]
    created_at: datetime


class ReviewReportView(_ContractModel):
    id: UUID
    workflow_run_id: UUID
    workflow_step_id: UUID
    attempt: int = Field(ge=1)
    status: Literal["APPROVED", "CHANGES_REQUESTED", "BLOCKED", "ERROR"]
    summary: str
    reviewed_commit_sha: str
    findings: tuple[dict[str, Any], ...] = ()
    evidence_refs: tuple[str, ...] = ()
    proposal: dict[str, Any] | None = None
    proposal_hash: str | None = None
    invocation: dict[str, Any] | None = None
    created_at: datetime
