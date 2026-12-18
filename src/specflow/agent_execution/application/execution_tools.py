from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True, slots=True)
class AgentCommandDescriptor:
    command_id: str
    description: str
    timeout_seconds: float


@dataclass(frozen=True, slots=True)
class CodingCommitResult:
    workspace_id: UUID
    branch_name: str
    commit_sha: str
    parent_commit_sha: str
    files_changed: tuple[str, ...]
    change_hash: str
    message: str


@dataclass(frozen=True, slots=True)
class CodingCommandResult:
    command_id: str
    status: str
    exit_code: int | None
    duration_ms: int
    summary: str
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class TestingCommandResult:
    workspace_id: UUID
    commit_sha: str
    run_id: str
    command_id: str
    outcome: str
    exit_code: int | None
    duration_ms: int
    tests_total: int | None
    tests_passed: int | None
    tests_failed: int | None
    tests_skipped: int | None
    summary: str
    error_code: str | None
    test_external_id: str
    test_content_hash: str
    evidence_external_id: str
    evidence_content_hash: str


class CodingToolbox(Protocol):
    def available_commands(self) -> tuple[AgentCommandDescriptor, ...]: ...
    def list_files(self, workspace_id: UUID, path: str) -> tuple[str, ...]: ...
    def read_file(self, workspace_id: UUID, path: str) -> str: ...
    def search_text(self, workspace_id: UUID, query: str) -> tuple[str, ...]: ...
    def write_file(self, workspace_id: UUID, path: str, content: str, *, create_only: bool) -> None: ...
    def commit(
        self,
        workspace_id: UUID,
        *,
        message: str,
        task_keys: tuple[str, ...],
        idempotency_key: str,
    ) -> CodingCommitResult: ...
    def run_command(self, workspace_id: UUID, command_id: str, *, idempotency_key: str) -> CodingCommandResult: ...


class TestingToolbox(Protocol):
    def available_commands(self) -> tuple[AgentCommandDescriptor, ...]: ...
    def run_command(
        self,
        workspace_id: UUID,
        command_id: str,
        *,
        idempotency_key: str,
    ) -> TestingCommandResult: ...
