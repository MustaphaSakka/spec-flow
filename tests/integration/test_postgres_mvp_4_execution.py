from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, select, text
from testcontainers.community.postgres import PostgresContainer

from specflow.agent_execution.adapters.llm_deterministic import DeterministicLlmGateway
from specflow.agent_execution.application.llm_contracts import LlmGenerationConfig
from specflow.bootstrap.mvp import MvpRuntime, MvpScenarioConfig, build_persisted_mvp_runtime, seed_workflow_requested
from specflow.bootstrap.mvp4 import (
    Mvp4Config,
    RegisteredRepositoryConfig,
    SandboxRuntimeConfig,
    WorkspaceRuntimeConfig,
)
from specflow.code_repository.adapters.outbound.git_cli import CliGitBackend
from specflow.code_repository.adapters.outbound.persistence.tables import (
    repository_workspaces,
    workspace_commits,
)
from specflow.code_repository.adapters.outbound.persistence.uow import SqlAlchemyCodeRepositoryUnitOfWorkFactory
from specflow.code_repository.application.contracts import (
    CommitWorkspaceCommand,
    RegisterRepositoryCommand,
)
from specflow.code_repository.application.workspace_service import RepositoryWorkspaceService
from specflow.code_repository.domain.errors import (
    NoChangesToCommitError,
    RepositoryNotRegisteredError,
    UnsafePathError,
    WorkspaceStateError,
)
from specflow.code_repository.domain.value_objects import WorkspaceStatus
from specflow.event_delivery.adapters.observability import InMemoryMetricsCollector, JsonDeliveryLogger
from specflow.human_approval.adapters.outbound.identity.local_config import LocalIdentityProvider
from specflow.human_approval.application.contracts import DecideApprovalCommand
from specflow.human_approval.domain.value_objects import DecisionOutcome, OperatorPrincipal
from specflow.quality_review.adapters.outbound.persistence.tables import evidence_bundles, test_runs
from specflow.quality_review.adapters.outbound.persistence.uow import SqlAlchemyQualityUnitOfWorkFactory
from specflow.quality_review.adapters.outbound.sandbox.deterministic import (
    DeterministicSandboxAdapter,
    ScriptedSandboxOutcome,
)
from specflow.quality_review.application.ports import QualityReviewServiceConfig
from specflow.quality_review.application.service import QualityReviewService
from specflow.quality_review.domain.value_objects import (
    CommandNotAllowedError,
    SandboxExecutionPolicy,
    SandboxRunStatus,
    TestCommandDefinition,
    TestOutcome,
)
from specflow.shared.ids import Uuid4Generator
from specflow.specification.adapters.outbound.persistence.tables import external_references
from specflow.workflow.adapters.persistence.tables import outbox_events as workflow_outbox_events

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)


class MutableClock:
    def __init__(self, now: datetime = START) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine", driver="psycopg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="module")
def migrated_engine(postgres_url: str) -> Iterator[Engine]:
    config = _alembic_config(postgres_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(postgres_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_engine(migrated_engine: Engine) -> Iterator[Engine]:
    tables = (
        "quality_review.evidence_bundles, quality_review.test_runs, "
        "code_repository.workspace_commits, code_repository.repository_workspaces, "
        "code_repository.registered_repositories, "
        "approval.outbox_events, approval.approval_commands, approval.approval_history, "
        "approval.approval_decisions, approval.approval_requests, "
        "eventing.audit_log, eventing.replay_commands, eventing.relay_attempts, eventing.subscriptions, "
        "eventing.dead_letters, eventing.inbox_messages, "
        "workflow.artifact_scope_index, workflow.outbox_events, workflow.workflow_commands, "
        "workflow.workflow_transitions, workflow.step_attempts, workflow.workflow_steps, workflow.workflow_runs, "
        "specification.audit_log, specification.sdd_commands, specification.sdd_events, "
        "specification.outbox_events, specification.trace_elements, specification.trace_links, "
        "specification.external_references, specification.validation_findings, "
        "specification.validation_reports, specification.approval_bindings, "
        "specification.artifact_versions, specification.artifacts, specification.scopes, "
        "specification.validation_rule_sets, specification.artifact_profiles, "
        "specification.artifact_type_definitions, github_integration.outbox_events"
    )
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
    yield migrated_engine


def _init_source_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    git = ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@local", "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-b", "main"], cwd=path, check=True, capture_output=True, text=True)
    (path / "README.md").write_text("# Sample repository\nhello from fixture\n", encoding="utf-8")
    tests_dir = path / "tests"
    tests_dir.mkdir()
    (tests_dir / "test_sample.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run([*git, "add", "-A"], cwd=path, check=True, capture_output=True, text=True)
    subprocess.run(
        [*git, "commit", "-m", "initial fixture commit"], cwd=path, check=True, capture_output=True, text=True
    )
    return path


def _git_output(path: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _workspace_service(db_engine: Engine, tmp_path: Path, clock: MutableClock) -> RepositoryWorkspaceService:
    return RepositoryWorkspaceService(
        uow_factory=SqlAlchemyCodeRepositoryUnitOfWorkFactory(db_engine),
        git_backend=CliGitBackend(timeout_seconds=30.0),
        workspace_root=tmp_path / "workspaces",
        clock=clock,
        id_generator=Uuid4Generator(),
        logger=JsonDeliveryLogger("specflow.code_repository"),
        metrics=InMemoryMetricsCollector(),
    )


def _count(db_engine: Engine, table: Any) -> int:
    with db_engine.connect() as connection:
        return int(connection.execute(select(func.count()).select_from(table)).scalar_one())


def _rows(db_engine: Engine, statement: Any) -> list[Any]:
    with db_engine.connect() as connection:
        return list(connection.execute(statement).all())


def test_workspace_lifecycle_branch_commit_isolation_security_and_cleanup(db_engine: Engine, tmp_path: Path) -> None:
    source = _init_source_repo(tmp_path / "source-repo")
    source_base = _git_output(source, "rev-parse", "main")
    clock = MutableClock()
    service = _workspace_service(db_engine, tmp_path, clock)
    service.register_repository(
        RegisterRepositoryCommand(
            repository_id=601,
            full_name="org/sample",
            clone_source=str(source.resolve()),
            default_branch="main",
        )
    )
    workflow_id = uuid4()
    created = service.ensure_workspace(workflow_id, 601)
    assert created.status == WorkspaceStatus.READY.value
    assert created.base_commit_sha == source_base
    assert created.head_commit_sha == source_base
    assert created.branch_name == f"specflow/{workflow_id}"
    workspace_path = tmp_path / "workspaces" / str(workflow_id)
    assert workspace_path.is_dir()
    assert _git_output(workspace_path, "rev-parse", "--abbrev-ref", "HEAD") == f"specflow/{workflow_id}"
    assert _git_output(workspace_path, "rev-parse", "HEAD") == source_base
    assert _git_output(source, "rev-parse", "main") == source_base

    replay = service.ensure_workspace(workflow_id, 601)
    assert replay.id == created.id
    assert replay.revision == created.revision

    activated = service.activate_workspace(workflow_id)
    assert activated.status == WorkspaceStatus.ACTIVE.value
    assert service.list_files(created.id) == ("README.md", "tests/test_sample.py")
    assert "hello from fixture" in service.read_file(created.id, "README.md")
    write = service.write_file(created.id, "src/change.py", "VALUE = 'hello'\n")
    assert write.created is True and write.path == "src/change.py"
    assert service.read_file(created.id, "src/change.py") == "VALUE = 'hello'\n"
    assert service.search_text(created.id, "hello") == (
        "README.md:2: hello from fixture",
        "src/change.py:1: VALUE = 'hello'",
    )
    with pytest.raises(UnsafePathError):
        service.write_file(created.id, "../escape.py", "no")
    with pytest.raises(UnsafePathError):
        service.write_file(created.id, ".git/config", "no")
    with pytest.raises(UnsafePathError):
        service.read_file(created.id, ".git/config")
    with pytest.raises(UnsafePathError):
        service.write_file(created.id, "C:/escape.py", "no")

    commit_command = CommitWorkspaceCommand(
        workflow_run_id=workflow_id,
        message="Add change file",
        task_keys=("TASK-001",),
        agent_role="coding_agent",
        idempotency_key="workspace-commit-1",
    )
    commit = service.commit_workspace(commit_command)
    assert commit.commit_sha != source_base
    assert commit.parent_commit_sha == source_base
    assert commit.files_changed == ("src/change.py",)
    assert commit.change_hash.startswith("sha256:")
    assert service.get_workspace(workflow_id).head_commit_sha == commit.commit_sha  # type: ignore[union-attr]
    replay_commit = service.commit_workspace(commit_command)
    assert replay_commit.created is False
    assert replay_commit.commit_sha == commit.commit_sha
    assert _count(db_engine, workspace_commits) == 1
    assert _git_output(source, "rev-parse", "main") == source_base

    second_workflow = uuid4()
    second = service.ensure_workspace(second_workflow, 601)
    assert second.id != created.id
    service.activate_workspace(second_workflow)
    with pytest.raises(NoChangesToCommitError):
        service.commit_workspace(
            CommitWorkspaceCommand(
                workflow_run_id=second_workflow,
                message="No changes",
                idempotency_key="workspace-commit-empty",
            )
        )
    assert second.branch_name == f"specflow/{second_workflow}"
    assert (tmp_path / "workspaces" / str(second_workflow)).is_dir()
    assert service.get_workspace(workflow_id).head_commit_sha == commit.commit_sha  # type: ignore[union-attr]
    assert service.get_workspace(second_workflow).head_commit_sha == source_base  # type: ignore[union-attr]

    with pytest.raises(RepositoryNotRegisteredError):
        service.ensure_workspace(uuid4(), 999)

    pending = service.request_cleanup(workflow_id)
    assert pending.status == WorkspaceStatus.CLEANUP_PENDING.value
    cleaned = service.cleanup_workspace(workflow_id)
    assert cleaned.status == WorkspaceStatus.CLEANED.value
    assert not workspace_path.exists()
    assert service.cleanup_workspace(workflow_id).status == WorkspaceStatus.CLEANED.value
    with pytest.raises(WorkspaceStateError):
        service.ensure_workspace(workflow_id, 601)
    assert (tmp_path / "workspaces" / str(second_workflow)).is_dir()
    assert _count(db_engine, repository_workspaces) == 2


def _testing_policy() -> SandboxExecutionPolicy:
    return SandboxExecutionPolicy(
        commands=(
            TestCommandDefinition(
                command_id="test:pass",
                program="pytest",
                args=("-q",),
                allowed_roles=frozenset({"testing"}),
                success_markers=("passed",),
                environment_error_markers=("environment broken",),
            ),
            TestCommandDefinition(
                command_id="test:fail",
                program="pytest",
                args=("-q",),
                allowed_roles=frozenset({"testing"}),
                success_markers=("passed",),
            ),
            TestCommandDefinition(
                command_id="test:nomarker",
                program="pytest",
                args=("-q",),
                allowed_roles=frozenset({"testing"}),
                success_markers=("passed",),
            ),
            TestCommandDefinition(
                command_id="test:timeout",
                program="pytest",
                args=("-q",),
                allowed_roles=frozenset({"testing"}),
                success_markers=("passed",),
            ),
            TestCommandDefinition(
                command_id="test:error",
                program="pytest",
                args=("-q",),
                allowed_roles=frozenset({"testing"}),
                success_markers=("passed",),
            ),
            TestCommandDefinition(
                command_id="code:lint",
                program="ruff",
                args=("check", "."),
                allowed_roles=frozenset({"coding"}),
                success_markers=("all checks passed",),
            ),
            TestCommandDefinition(
                command_id="test:env-error",
                program="pytest",
                args=("-q",),
                allowed_roles=frozenset({"testing"}),
                success_markers=("passed",),
                environment_error_markers=("environment broken",),
            ),
        )
    )


def _quality_service(
    db_engine: Engine, workspace_service: RepositoryWorkspaceService, clock: MutableClock
) -> QualityReviewService:
    outcomes = {
        "test:pass": (ScriptedSandboxOutcome(SandboxRunStatus.SUCCEEDED, 0, "2 passed in 0.01s"),),
        "test:fail": (ScriptedSandboxOutcome(SandboxRunStatus.FAILED, 1, "1 failed, 1 passed in 0.02s"),),
        "test:nomarker": (ScriptedSandboxOutcome(SandboxRunStatus.SUCCEEDED, 0, "done"),),
        "test:timeout": (
            ScriptedSandboxOutcome(
                SandboxRunStatus.TIMED_OUT,
                None,
                "",
                "",
                timed_out=True,
                error_code="SANDBOX_TIMEOUT",
            ),
        ),
        "test:error": (ScriptedSandboxOutcome(SandboxRunStatus.ERROR, None, error_code="SANDBOX_UNAVAILABLE"),),
        "test:env-error": (ScriptedSandboxOutcome(SandboxRunStatus.FAILED, 1, "environment broken"),),
        "code:lint": (ScriptedSandboxOutcome(SandboxRunStatus.SUCCEEDED, 0, "All checks passed!"),),
    }
    sandbox = DeterministicSandboxAdapter(outcomes=outcomes)
    from specflow.bootstrap.mvp4 import WorkspaceExecutionAdapter

    return QualityReviewService(
        uow_factory=SqlAlchemyQualityUnitOfWorkFactory(db_engine),
        sandbox=sandbox,
        workspace_port=WorkspaceExecutionAdapter(workspace_service),
        config=QualityReviewServiceConfig(policy=_testing_policy()),
        clock=clock,
        id_generator=Uuid4Generator(),
        logger=JsonDeliveryLogger("specflow.quality_review"),
        metrics=InMemoryMetricsCollector(),
    )


def test_quality_review_runs_evidence_classification_and_idempotence(db_engine: Engine, tmp_path: Path) -> None:
    source = _init_source_repo(tmp_path / "source-quality")
    clock = MutableClock()
    workspace_service = _workspace_service(db_engine, tmp_path, clock)
    workspace_service.register_repository(
        RegisterRepositoryCommand(
            repository_id=602,
            full_name="org/quality",
            clone_source=str(source.resolve()),
            default_branch="main",
        )
    )
    workflow_id = uuid4()
    workspace = workspace_service.ensure_workspace(workflow_id, 602)
    workspace_service.activate_workspace(workflow_id)
    workspace_service.write_file(workspace.id, "src/quality.py", "VALUE = 1\n")
    commit = workspace_service.commit_workspace(
        CommitWorkspaceCommand(
            workflow_run_id=workflow_id,
            message="quality commit",
            idempotency_key="quality-commit",
        )
    )
    quality = _quality_service(db_engine, workspace_service, clock)
    pass_result = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:pass",
        idempotency_key="quality-pass-1",
    )
    assert pass_result.outcome is TestOutcome.PASS
    assert pass_result.exit_code == 0
    assert pass_result.tests_passed == 2 and pass_result.tests_total == 2
    assert pass_result.evidence_external_id == f"evidence:{pass_result.evidence_bundle_id}"
    assert pass_result.test_content_hash.startswith("sha256:") and len(pass_result.test_content_hash) == 71
    assert pass_result.evidence_content_hash.startswith("sha256:") and len(pass_result.evidence_content_hash) == 71
    replay = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:pass",
        idempotency_key="quality-pass-1",
    )
    assert replay.run_id == pass_result.run_id and replay.created is False
    assert _count(db_engine, test_runs) == 1
    assert _count(db_engine, evidence_bundles) == 1

    fail_result = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:fail",
        idempotency_key="quality-fail-1",
    )
    assert fail_result.outcome is TestOutcome.FAIL
    assert fail_result.error_code == "TESTS_FAILED"
    assert fail_result.tests_failed == 1 and fail_result.tests_passed == 1
    nomarker = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:nomarker",
        idempotency_key="quality-nomarker-1",
    )
    assert nomarker.outcome is TestOutcome.BLOCKED
    assert nomarker.error_code == "SUCCESS_MARKER_MISSING"
    timeout = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:timeout",
        idempotency_key="quality-timeout-1",
    )
    assert timeout.outcome is TestOutcome.BLOCKED and timeout.error_code == "SANDBOX_TIMEOUT"
    error = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:error",
        idempotency_key="quality-error-1",
    )
    assert error.outcome is TestOutcome.ERROR and error.error_code == "SANDBOX_UNAVAILABLE"
    env_error = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:env-error",
        idempotency_key="quality-env-1",
    )
    assert env_error.outcome is TestOutcome.BLOCKED and env_error.error_code == "ENVIRONMENT_ERROR"
    with pytest.raises(CommandNotAllowedError):
        quality.run_test_command(
            workflow_run_id=workflow_id,
            workspace_id=workspace.id,
            command_id="code:lint",
            idempotency_key="quality-unauth-1",
            role="testing",
        )
    lint = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="code:lint",
        idempotency_key="quality-lint-1",
        role="coding",
    )
    assert lint.outcome is TestOutcome.PASS
    assert all(run.commit_sha == commit.commit_sha for run in quality.list_test_runs(workflow_id))

    workspace_service.write_file(workspace.id, "src/uncommitted.py", "VALUE = 2\n")
    dirty = quality.run_test_command(
        workflow_run_id=workflow_id,
        workspace_id=workspace.id,
        command_id="test:pass",
        idempotency_key="quality-dirty-1",
    )
    assert dirty.outcome is TestOutcome.BLOCKED and dirty.error_code == "WORKSPACE_NOT_CLEAN"


def _identity_provider() -> LocalIdentityProvider:
    return LocalIdentityProvider(
        {
            "alice": OperatorPrincipal(
                operator_id="alice",
                roles=frozenset({"maintainer"}),
                permissions=frozenset({"approval.read", "approval.decide"}),
            )
        }
    )


def _drive(
    mvp: MvpRuntime,
    *,
    repository_id: int,
    issue_number: int,
    predicate: Callable[[Any], bool],
    max_cycles: int = 400,
) -> Any:
    last_view = None
    for _ in range(max_cycles):
        mvp.runtime.maintenance_runner.run_once()
        last_view = mvp.runtime.orchestrator.get_latest_workflow_for_issue(repository_id, issue_number)
        if last_view is not None and predicate(last_view):
            return last_view
    state = last_view.state if last_view is not None else "NO_WORKFLOW"
    raise AssertionError(f"condition not reached in {max_cycles} cycles (state={state})")


def _approve_pending(mvp: MvpRuntime, clock: MutableClock, key: str) -> None:
    assert mvp.human_approval is not None
    pending = mvp.human_approval.list_pending_requests("alice")
    assert len(pending) == 1
    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=pending[0].id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="ok",
            idempotency_key=key,
        )
    )


def _mvp4_runtime(
    db_engine: Engine,
    tmp_path: Path,
    source_repo: Path,
    clock: MutableClock,
    *,
    outcomes: dict[str, tuple[ScriptedSandboxOutcome, ...]],
    max_correction_iterations: int = 3,
    pr_gate_enabled: bool = True,
    repository_id: int = 701,
) -> MvpRuntime:
    policy = SandboxExecutionPolicy(
        commands=(
            TestCommandDefinition(
                command_id="test:pytest",
                program="pytest",
                args=("-q",),
                allowed_roles=frozenset({"testing"}),
                description="Run repository test suite",
                success_markers=("passed",),
            ),
        )
    )
    mvp4_config = Mvp4Config(
        workspace=WorkspaceRuntimeConfig(
            workspace_root=tmp_path / "workspaces",
            repositories=(
                RegisteredRepositoryConfig(
                    repository_id=repository_id,
                    full_name="org/sample",
                    clone_source=str(source_repo.resolve()),
                    default_branch="main",
                ),
            ),
        ),
        policy=policy,
        sandbox=SandboxRuntimeConfig(mode="deterministic", deterministic_outcomes=outcomes),
    )
    config = MvpScenarioConfig(
        agent_mode="cognitive",
        mvp4=mvp4_config,
        max_correction_iterations=max_correction_iterations,
        pr_gate_enabled=pr_gate_enabled,
    )
    return build_persisted_mvp_runtime(
        engine=db_engine,
        content_store_path=tmp_path / "content",
        identity_provider=_identity_provider(),
        config=config,
        clock=clock,
        llm_gateway=DeterministicLlmGateway(),
        llm_generation=LlmGenerationConfig(temperature=0.0, max_output_tokens=4096),
    )


def test_mvp4_deterministic_pipeline_coding_testing_correction_and_completion(
    db_engine: Engine, tmp_path: Path
) -> None:
    source = _init_source_repo(tmp_path / "source-e2e")
    clock = MutableClock()
    fail_outcome = ScriptedSandboxOutcome(SandboxRunStatus.FAILED, 1, "1 failed, 1 passed in 0.02s", "", duration_ms=2)
    pass_outcome = ScriptedSandboxOutcome(SandboxRunStatus.SUCCEEDED, 0, "2 passed in 0.01s", "", duration_ms=1)
    mvp = _mvp4_runtime(
        db_engine,
        tmp_path,
        source,
        clock,
        outcomes={"test:pytest": (fail_outcome, pass_outcome)},
        repository_id=701,
    )
    seed_workflow_requested(db_engine, clock.now(), repository_id=701, issue_number=1, correlation_id="corr-mvp4-e2e")
    _drive(
        mvp,
        repository_id=701,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    _approve_pending(mvp, clock, "mvp4-spec")
    _drive(
        mvp,
        repository_id=701,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    _approve_pending(mvp, clock, "mvp4-plan")
    pr_or_final = _drive(
        mvp,
        repository_id=701,
        issue_number=1,
        predicate=lambda view: view.state in ("AWAITING_PR_APPROVAL", "COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    if pr_or_final.state == "AWAITING_PR_APPROVAL":
        _approve_pending(mvp, clock, "mvp4-pr")
        completed = _drive(
            mvp,
            repository_id=701,
            issue_number=1,
            predicate=lambda view: view.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
        )
    else:
        completed = pr_or_final
    assert completed.state == "COMPLETED"
    assert completed.terminal_reason == "pull_request_created"
    step_names = [step.step_name for step in completed.steps]
    assert step_names.count("implement") == 2
    assert step_names.count("test") == 2
    assert completed.iteration_counts == {"correction": 1}
    assert mvp.mvp4_components is not None
    workspace = mvp.mvp4_components.workspace_service.get_workspace(completed.id)
    assert workspace is not None
    assert workspace.status == WorkspaceStatus.COMPLETED.value
    assert workspace.head_commit_sha is not None
    assert workspace.branch_name == f"specflow/{completed.id}"
    assert _count(db_engine, workspace_commits) == 2
    assert _count(db_engine, test_runs) == 2
    assert _count(db_engine, evidence_bundles) == 2
    reference_rows = _rows(
        db_engine,
        select(external_references.c.kind, external_references.c.external_id, external_references.c.external_version),
    )
    kinds = [str(row.kind) for row in reference_rows]
    assert kinds.count("CODE_CHANGE") == 2
    assert kinds.count("TEST") == 2
    assert kinds.count("EVIDENCE") == 2
    assert any(str(row.external_id) == f"branch:specflow/{completed.id}" for row in reference_rows)
    # Aucun nettoyage automatique de workspace (OQ-06) : le dossier existe toujours après COMPLETED.
    workspace_path = tmp_path / "workspaces" / str(completed.id)
    assert workspace_path.is_dir()
    mvp.mvp4_components.workspace_service.request_cleanup(completed.id)
    cleaned = mvp.mvp4_components.workspace_service.cleanup_workspace(completed.id)
    assert cleaned.status == WorkspaceStatus.CLEANED.value
    assert not workspace_path.exists()
    assert _count(db_engine, workspace_commits) == 2
    assert _rows(
        db_engine,
        select(workflow_outbox_events.c.event_type).where(workflow_outbox_events.c.aggregate_id == completed.id),
    )


def test_mvp4_coding_testing_correction_exhaustion_escalates_and_keeps_evidence(
    db_engine: Engine, tmp_path: Path
) -> None:
    source = _init_source_repo(tmp_path / "source-exhaust")
    clock = MutableClock()
    fail_outcome = ScriptedSandboxOutcome(SandboxRunStatus.FAILED, 1, "1 failed", "")
    mvp = _mvp4_runtime(
        db_engine,
        tmp_path,
        source,
        clock,
        outcomes={"test:pytest": (fail_outcome,)},
        max_correction_iterations=1,
        repository_id=702,
    )
    seed_workflow_requested(
        db_engine, clock.now(), repository_id=702, issue_number=1, correlation_id="corr-mvp4-exhaust"
    )
    _drive(
        mvp,
        repository_id=702,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    _approve_pending(mvp, clock, "mvp4-exhaust-spec")
    _drive(
        mvp,
        repository_id=702,
        issue_number=1,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    _approve_pending(mvp, clock, "mvp4-exhaust-plan")
    final = _drive(
        mvp,
        repository_id=702,
        issue_number=1,
        predicate=lambda view: view.state in ("COMPLETED", "FAILED", "CANCELLED", "ESCALATED"),
    )
    assert final.state == "ESCALATED"
    assert final.escalation_reason == "ITERATIONS_EXHAUSTED"
    assert final.iteration_counts == {"correction": 1}
    assert [step.step_name for step in final.steps].count("implement") == 2
    assert [step.step_name for step in final.steps].count("test") == 2
    assert _count(db_engine, test_runs) == 2
    assert _count(db_engine, evidence_bundles) == 2
    assert _count(db_engine, workspace_commits) == 2
    workspaces = _rows(db_engine, select(repository_workspaces.c.status))
    assert [str(row.status) for row in workspaces] == ["ACTIVE"]


@pytest.mark.skipif(
    os.environ.get("SPECFLOW_SANDBOX_DOCKER_TESTS") != "1",
    reason="opt-in Docker sandbox test (set SPECFLOW_SANDBOX_DOCKER_TESTS=1 and image env)",
)
def test_mvp4_docker_sandbox_opt_in_real_execution(tmp_path: Path) -> None:
    from specflow.quality_review.adapters.outbound.sandbox.docker import (
        DockerSandboxAdapter,
        DockerSandboxConfig,
    )
    from specflow.quality_review.application.contracts import SandboxExecutionRequest

    image = os.environ.get("SPECFLOW_SANDBOX_TEST_IMAGE")
    assert image
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "hello.txt").write_text("host-data", encoding="utf-8")
    adapter = DockerSandboxAdapter(DockerSandboxConfig(image=image))
    request = SandboxExecutionRequest(
        execution_id=uuid4(),
        workflow_run_id=uuid4(),
        workspace_id=uuid4(),
        workspace_host_path=workspace,
        workspace_read_only=True,
        commit_sha="a" * 40,
        command_id="smoke",
        program="python",
        args=("-c", "print('sandbox-ok'); import pathlib; print(pathlib.Path('/workspace/hello.txt').read_text())"),
        working_directory=".",
        timeout_seconds=30.0,
    )
    result = adapter.execute(request)
    assert result.status is SandboxRunStatus.SUCCEEDED
    assert "sandbox-ok" in result.stdout and "host-data" in result.stdout
    denied_write = SandboxExecutionRequest(
        execution_id=uuid4(),
        workflow_run_id=uuid4(),
        workspace_id=uuid4(),
        workspace_host_path=workspace,
        workspace_read_only=True,
        commit_sha="a" * 40,
        command_id="smoke-write",
        program="python",
        args=("-c", "from pathlib import Path; Path('/workspace/x').write_text('x')"),
        working_directory=".",
        timeout_seconds=30.0,
    )
    write_result = adapter.execute(denied_write)
    assert write_result.status is SandboxRunStatus.FAILED
    assert not (workspace / "x").exists()
