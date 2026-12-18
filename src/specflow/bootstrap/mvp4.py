from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from ..agent_execution.application.execution_agents import CodingAgentConfig, TestingAgentConfig
from ..agent_execution.application.execution_tools import (
    AgentCommandDescriptor,
    CodingCommandResult,
    CodingCommitResult,
    TestingCommandResult,
)
from ..code_repository.adapters.outbound.git_cli import (
    CliGitBackend,
    build_environment_credential_provider,
)
from ..code_repository.adapters.outbound.persistence.uow import (
    SqlAlchemyCodeRepositoryUnitOfWorkFactory,
)
from ..code_repository.application.contracts import (
    CommitWorkspaceCommand,
    RegisterRepositoryCommand,
    WorkspaceView,
)
from ..code_repository.application.ports import WorkspaceLimits
from ..code_repository.application.workspace_service import RepositoryWorkspaceService
from ..quality_review.adapters.outbound.persistence.uow import (
    SqlAlchemyQualityUnitOfWorkFactory,
)
from ..quality_review.adapters.outbound.sandbox.deterministic import (
    DeterministicSandboxAdapter,
    ScriptedSandboxOutcome,
)
from ..quality_review.adapters.outbound.sandbox.docker import (
    DockerSandboxAdapter,
    DockerSandboxConfig,
)
from ..quality_review.application.ports import (
    QualityReviewServiceConfig,
    SandboxPort,
    WorkspaceExecutionTarget,
)
from ..quality_review.application.service import QualityReviewService
from ..quality_review.domain.value_objects import SandboxExecutionPolicy
from ..shared.clock import Clock
from ..shared.ids import IdGenerator
from ..shared.tracing import NoOpTracer, TechnicalTracer
from ..workflow.application.ports import WorkspaceSnapshot


@dataclass(frozen=True, slots=True)
class RegisteredRepositoryConfig:
    repository_id: int
    full_name: str
    clone_source: str
    default_branch: str = "main"
    active: bool = True
    github_installation_id: int | None = None
    github_owner: str | None = None
    github_repo: str | None = None
    pr_base_branch: str | None = None
    push_remote_url: str | None = None
    pr_enabled: bool = True


@dataclass(frozen=True, slots=True)
class WorkspaceRuntimeConfig:
    workspace_root: Path
    repositories: tuple[RegisteredRepositoryConfig, ...] = ()
    limits: WorkspaceLimits = field(default_factory=WorkspaceLimits)
    git_timeout_seconds: float = 60.0


@dataclass(frozen=True, slots=True)
class SandboxRuntimeConfig:
    mode: Literal["docker", "deterministic"] = "deterministic"
    image: str | None = None
    docker_binary: str = "docker"
    cpus: float = 1.0
    memory_mb: int = 512
    pids_limit: int = 128
    tmpfs_mb: int = 64
    timeout_grace_seconds: float = 5.0
    deterministic_outcomes: Mapping[str, tuple[ScriptedSandboxOutcome, ...]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Mvp4Config:
    workspace: WorkspaceRuntimeConfig
    policy: SandboxExecutionPolicy
    sandbox: SandboxRuntimeConfig = field(default_factory=SandboxRuntimeConfig)
    coding: CodingAgentConfig = field(default_factory=CodingAgentConfig)
    testing: TestingAgentConfig = field(default_factory=TestingAgentConfig)


class WorkspaceStepAdapter:
    """Adaptateur composition root entre workflow et code_repository (aucun import direct)."""

    def __init__(self, service: RepositoryWorkspaceService) -> None:
        self._service = service

    @staticmethod
    def _map(view: WorkspaceView) -> WorkspaceSnapshot:
        return WorkspaceSnapshot(
            workspace_id=view.id,
            workflow_run_id=view.workflow_run_id,
            repository_id=view.repository_id,
            branch_name=view.branch_name,
            base_commit_sha=view.base_commit_sha or "",
            head_commit_sha=view.head_commit_sha,
            status=view.status,
            base_branch=view.base_branch,
        )

    def ensure_workspace(self, workflow_run_id: UUID, repository_id: int) -> WorkspaceSnapshot:
        return self._map(self._service.ensure_workspace(workflow_run_id, repository_id))

    def activate_workspace(self, workflow_run_id: UUID) -> WorkspaceSnapshot:
        return self._map(self._service.activate_workspace(workflow_run_id))

    def get_workspace(self, workflow_run_id: UUID) -> WorkspaceSnapshot | None:
        view = self._service.get_workspace(workflow_run_id)
        return self._map(view) if view is not None else None

    def complete_workspace(self, workflow_run_id: UUID) -> WorkspaceSnapshot:
        return self._map(self._service.complete_workspace(workflow_run_id))

    def fail_workspace(self, workflow_run_id: UUID, error_code: str) -> WorkspaceSnapshot:
        return self._map(self._service.fail_workspace(workflow_run_id, error_code))

    def get_workspace_diff(self, workflow_run_id: UUID, *, max_chars: int = 60_000) -> str:
        return self._service.get_workspace_diff(workflow_run_id, max_chars=max_chars)


class WorkspaceExecutionAdapter:
    def __init__(self, service: RepositoryWorkspaceService) -> None:
        self._service = service

    def get_execution_target(self, workspace_id: UUID) -> WorkspaceExecutionTarget | None:
        info = self._service.get_execution_info(workspace_id)
        if info is None:
            return None
        return WorkspaceExecutionTarget(
            workspace_id=info.workspace_id,
            workflow_run_id=info.workflow_run_id,
            branch_name=info.branch_name,
            base_commit_sha=info.base_commit_sha,
            head_commit_sha=info.head_commit_sha,
            workspace_host_path=info.host_path,
            clean=info.clean,
            status=info.status,
        )


class CodingToolboxAdapter:
    def __init__(self, workspace_service: RepositoryWorkspaceService, quality_service: QualityReviewService) -> None:
        self._workspace = workspace_service
        self._quality = quality_service

    def available_commands(self) -> tuple[AgentCommandDescriptor, ...]:
        return tuple(
            AgentCommandDescriptor(
                command_id=item.command_id,
                description=item.description,
                timeout_seconds=item.timeout_seconds,
            )
            for item in self._quality.available_commands(role="coding")
        )

    def list_files(self, workspace_id: UUID, path: str) -> tuple[str, ...]:
        return self._workspace.list_files(workspace_id, path)

    def read_file(self, workspace_id: UUID, path: str) -> str:
        return self._workspace.read_file(workspace_id, path)

    def search_text(self, workspace_id: UUID, query: str) -> tuple[str, ...]:
        return self._workspace.search_text(workspace_id, query)

    def write_file(self, workspace_id: UUID, path: str, content: str, *, create_only: bool) -> None:
        self._workspace.write_file(workspace_id, path, content, create_only=create_only)

    def commit(
        self,
        workspace_id: UUID,
        *,
        message: str,
        task_keys: tuple[str, ...],
        idempotency_key: str,
    ) -> CodingCommitResult:
        workspace = self._workspace.get_workspace_by_id(workspace_id)
        commit = self._workspace.commit_workspace(
            CommitWorkspaceCommand(
                workflow_run_id=workspace.workflow_run_id,
                message=message,
                task_keys=task_keys,
                agent_role="coding_agent",
                idempotency_key=idempotency_key,
            )
        )
        return CodingCommitResult(
            workspace_id=commit.workspace_id,
            branch_name=commit.branch_name,
            commit_sha=commit.commit_sha,
            parent_commit_sha=commit.parent_commit_sha,
            files_changed=commit.files_changed,
            change_hash=commit.change_hash,
            message=commit.message,
        )

    def run_command(self, workspace_id: UUID, command_id: str, *, idempotency_key: str) -> CodingCommandResult:
        workspace = self._workspace.get_workspace_by_id(workspace_id)
        result = self._quality.run_test_command(
            workflow_run_id=workspace.workflow_run_id,
            workspace_id=workspace_id,
            command_id=command_id,
            idempotency_key=idempotency_key,
            role="coding",
        )
        return CodingCommandResult(
            command_id=result.command_id,
            status=result.outcome.value,
            exit_code=result.exit_code,
            duration_ms=result.duration_ms,
            summary=result.summary,
            error_code=result.error_code,
        )


class TestingToolboxAdapter:
    def __init__(self, workspace_service: RepositoryWorkspaceService, quality_service: QualityReviewService) -> None:
        self._workspace = workspace_service
        self._quality = quality_service

    def available_commands(self) -> tuple[AgentCommandDescriptor, ...]:
        return tuple(
            AgentCommandDescriptor(
                command_id=item.command_id,
                description=item.description,
                timeout_seconds=item.timeout_seconds,
            )
            for item in self._quality.available_commands(role="testing")
        )

    def run_command(self, workspace_id: UUID, command_id: str, *, idempotency_key: str) -> TestingCommandResult:
        workspace = self._workspace.get_workspace_by_id(workspace_id)
        result = self._quality.run_test_command(
            workflow_run_id=workspace.workflow_run_id,
            workspace_id=workspace_id,
            command_id=command_id,
            idempotency_key=idempotency_key,
            role="testing",
        )
        return TestingCommandResult(
            workspace_id=result.workspace_id,
            commit_sha=result.commit_sha,
            run_id=str(result.run_id),
            command_id=result.command_id,
            outcome=result.outcome.value,
            exit_code=result.exit_code,
            duration_ms=result.duration_ms,
            tests_total=result.tests_total,
            tests_passed=result.tests_passed,
            tests_failed=result.tests_failed,
            tests_skipped=result.tests_skipped,
            summary=result.summary,
            error_code=result.error_code,
            test_external_id=result.test_external_id,
            test_content_hash=result.test_content_hash,
            evidence_external_id=result.evidence_external_id,
            evidence_content_hash=result.evidence_content_hash,
        )


@dataclass(frozen=True, slots=True)
class Mvp4Components:
    workspace_service: RepositoryWorkspaceService
    quality_service: QualityReviewService
    git_backend: CliGitBackend
    workspace_step_port: WorkspaceStepAdapter
    coding_toolbox: CodingToolboxAdapter
    testing_toolbox: TestingToolboxAdapter


def build_mvp4_components(
    *,
    engine: Any,
    config: Mvp4Config,
    clock: Clock,
    id_generator: IdGenerator,
    logger: Any,
    metrics: Any,
    tracer: TechnicalTracer | None = None,
    environ: Mapping[str, str] | None = None,
) -> Mvp4Components:
    runtime_tracer = tracer if tracer is not None else NoOpTracer()
    env = dict(os.environ if environ is None else environ)
    credential_provider = build_environment_credential_provider(env)
    git_backend = CliGitBackend(
        timeout_seconds=config.workspace.git_timeout_seconds,
        credential_provider=credential_provider,
    )
    workspace_service = RepositoryWorkspaceService(
        uow_factory=SqlAlchemyCodeRepositoryUnitOfWorkFactory(engine),
        git_backend=git_backend,
        workspace_root=config.workspace.workspace_root,
        clock=clock,
        id_generator=id_generator,
        limits=config.workspace.limits,
        logger=logger,
        metrics=metrics,
        tracer=runtime_tracer,
    )
    for repo in config.workspace.repositories:
        workspace_service.register_repository(
            RegisterRepositoryCommand(
                repository_id=repo.repository_id,
                full_name=repo.full_name,
                clone_source=repo.clone_source,
                default_branch=repo.default_branch,
                active=repo.active,
            )
        )
    sandbox: SandboxPort
    if config.sandbox.mode == "docker":
        if config.sandbox.image is None:
            raise ValueError("docker sandbox mode requires an explicit image")
        sandbox = DockerSandboxAdapter(
            DockerSandboxConfig(
                image=config.sandbox.image,
                docker_binary=config.sandbox.docker_binary,
                cpus=config.sandbox.cpus,
                memory_mb=config.sandbox.memory_mb,
                pids_limit=config.sandbox.pids_limit,
                tmpfs_mb=config.sandbox.tmpfs_mb,
                timeout_grace_seconds=config.sandbox.timeout_grace_seconds,
            ),
            tracer=runtime_tracer,
            environ=env,
        )
    else:
        sandbox = DeterministicSandboxAdapter(
            outcomes=config.sandbox.deterministic_outcomes,
            tracer=runtime_tracer,
        )
    quality_service = QualityReviewService(
        uow_factory=SqlAlchemyQualityUnitOfWorkFactory(engine),
        sandbox=sandbox,
        workspace_port=WorkspaceExecutionAdapter(workspace_service),
        config=QualityReviewServiceConfig(policy=config.policy),
        clock=clock,
        id_generator=id_generator,
        logger=logger,
        metrics=metrics,
        tracer=runtime_tracer,
    )
    return Mvp4Components(
        workspace_service=workspace_service,
        quality_service=quality_service,
        git_backend=git_backend,
        workspace_step_port=WorkspaceStepAdapter(workspace_service),
        coding_toolbox=CodingToolboxAdapter(workspace_service, quality_service),
        testing_toolbox=TestingToolboxAdapter(workspace_service, quality_service),
    )
