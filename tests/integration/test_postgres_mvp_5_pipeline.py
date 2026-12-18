from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, select, text
from testcontainers.community.postgres import PostgresContainer

from github_support import FakeGitHubState, generate_rsa_key_pem, make_transport, parse_context
from observability_support import RecordingTracer
from specflow.agent_execution.adapters.llm_deterministic import DeterministicLlmGateway
from specflow.agent_execution.application.llm_contracts import (
    LlmGenerationConfig,
    LlmRequest,
    LlmResponse,
    LlmUsage,
)
from specflow.agent_execution.domain.value_objects import AgentName
from specflow.bootstrap.mvp import (
    MvpRuntime,
    MvpScenarioConfig,
    build_persisted_mvp_runtime,
    seed_workflow_requested,
)
from specflow.bootstrap.mvp4 import (
    Mvp4Config,
    RegisteredRepositoryConfig,
    SandboxRuntimeConfig,
    WorkspaceRuntimeConfig,
)
from specflow.bootstrap.mvp5 import GitHubRuntimeConfig, Mvp5Config
from specflow.github_integration.adapters.outbound.persistence.tables import (
    pull_request_events,
    pull_requests,
)
from specflow.human_approval.adapters.outbound.identity.local_config import LocalIdentityProvider
from specflow.human_approval.adapters.outbound.persistence.tables import approval_requests
from specflow.human_approval.application.contracts import (
    CreateApprovalRequestCommand,
    DecideApprovalCommand,
    PullRequestProposalContract,
)
from specflow.human_approval.domain.errors import InvalidApprovalRequestError, UnauthorizedOperatorError
from specflow.human_approval.domain.value_objects import (
    DecisionOutcome,
    GateType,
    OperatorPrincipal,
    PullRequestProposal,
)
from specflow.quality_review.adapters.outbound.persistence.tables import review_reports
from specflow.quality_review.adapters.outbound.sandbox.deterministic import ScriptedSandboxOutcome
from specflow.quality_review.domain.value_objects import (
    SandboxExecutionPolicy,
    SandboxRunStatus,
    TestCommandDefinition,
)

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
        "github_integration.pull_request_events, github_integration.pull_requests, "
        "quality_review.review_reports, quality_review.evidence_bundles, quality_review.test_runs, "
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
        "specification.artifact_type_definitions, github_integration.outbox_events, "
        "github_integration.issue_intakes, github_integration.webhook_deliveries, "
        "github_integration.registered_repositories"
    )
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
    yield migrated_engine


@pytest.fixture(scope="module")
def rsa_pem() -> str:
    return generate_rsa_key_pem(1024, seed=987654)


def _identity_provider() -> LocalIdentityProvider:
    return LocalIdentityProvider(
        {
            "alice": OperatorPrincipal(
                operator_id="alice",
                roles=frozenset({"maintainer"}),
                permissions=frozenset({"approval.read", "approval.decide"}),
            ),
            "workflow_orchestrator": OperatorPrincipal(
                operator_id="workflow_orchestrator",
                roles=frozenset({"maintainer"}),
                permissions=frozenset({"approval.read", "approval.decide"}),
            ),
        }
    )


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


def _clone_bare(source: Path, bare: Path) -> Path:
    subprocess.run(
        ["git", "clone", "--bare", str(source), str(bare)],
        check=True,
        capture_output=True,
        text=True,
    )
    return bare


class VariantDeterministicGateway(DeterministicLlmGateway):
    """Gateway déterministe avec contenus de code variés et revue demandant des changements."""

    def __init__(self, *, review_changes: int = 0) -> None:
        super().__init__()
        self._review_changes_left = review_changes
        self._coding_writes = 0

    def complete(self, request: LlmRequest) -> LlmResponse:
        if request.metadata.agent_name is AgentName.REVIEW and self._review_changes_left > 0:
            context = parse_context(request)
            workspace = context.get("workspace") if isinstance(context.get("workspace"), dict) else {}
            head = str(workspace.get("head_commit_sha") or ("0" * 40))
            evidence = context.get("evidence") if isinstance(context.get("evidence"), list) else []
            refs = [
                str(item.get("external_id"))
                for item in evidence
                if isinstance(item, dict) and isinstance(item.get("external_id"), str)
            ][:2]
            self._review_changes_left -= 1
            output = {
                "status": "CHANGES_REQUESTED",
                "summary": "A blocking review finding requires a correction",
                "reviewed_commit_sha": head,
                "findings": [
                    {
                        "severity": "BLOCKER",
                        "category": "correctness",
                        "file_path": "specflow_change.py",
                        "line_start": 1,
                        "line_end": 2,
                        "description": "Generated implementation needs a correction",
                        "recommendation": "Adjust the implementation and rerun tests",
                        "evidence_refs": refs,
                        "blocking": True,
                    }
                ],
                "evidence_refs": refs,
                "confidence": "HIGH",
            }
            text_value = json.dumps(output, sort_keys=True)
            return LlmResponse(
                text=text_value,
                structured_output=output,
                provider=self.provider,
                model=self.model,
                usage=LlmUsage(prompt_tokens=100, completion_tokens=50, total_tokens=150),
                finish_reason="stop",
                request_id="scripted-review-changes",
                latency_ms=0.0,
                attempts=1,
            )
        response = super().complete(request)
        if (
            request.metadata.agent_name is AgentName.CODING
            and isinstance(response.structured_output, dict)
            and response.structured_output.get("action") in ("write_file", "create_file")
        ):
            self._coding_writes += 1
            output = dict(response.structured_output)
            output["content"] = f"{output.get('content', '')}\nVARIANT = {self._coding_writes}\n"
            text_value = json.dumps(output, sort_keys=True)
            return response.model_copy(update={"text": text_value, "structured_output": output})
        return response


def _mvp5_runtime(
    db_engine: Engine,
    tmp_path: Path,
    source: Path,
    bare: Path,
    clock: MutableClock,
    state: FakeGitHubState,
    rsa_pem: str,
    *,
    gateway: DeterministicLlmGateway | None = None,
    repository_id: int = 801,
    pr_gate_enabled: bool = True,
    push_remote_url: str | None = None,
    tracer: RecordingTracer | None = None,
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
    pass_outcome = ScriptedSandboxOutcome(SandboxRunStatus.SUCCEEDED, 0, "2 passed in 0.01s", "", duration_ms=1)
    mvp4_config = Mvp4Config(
        workspace=WorkspaceRuntimeConfig(
            workspace_root=tmp_path / "workspaces",
            repositories=(
                RegisteredRepositoryConfig(
                    repository_id=repository_id,
                    full_name="org/sample",
                    clone_source=str(source.resolve()),
                    default_branch="main",
                    github_installation_id=1,
                    github_owner="org",
                    github_repo="sample",
                    pr_base_branch="main",
                    push_remote_url=push_remote_url if push_remote_url is not None else str(bare),
                    pr_enabled=True,
                ),
            ),
        ),
        policy=policy,
        sandbox=SandboxRuntimeConfig(
            mode="deterministic",
            deterministic_outcomes={"test:pytest": (pass_outcome,)},
        ),
    )
    github = GitHubRuntimeConfig(
        app_id=42,
        private_key_pem=rsa_pem,
        api_base_url="https://github.test",
        max_attempts=2,
        base_backoff_seconds=0.0,
        max_backoff_seconds=0.0,
        jitter_ratio=0.0,
        transport=make_transport(state),
        sleep=lambda _: None,
    )
    config = MvpScenarioConfig(
        agent_mode="cognitive",
        mvp4=mvp4_config,
        mvp5=Mvp5Config(github=github),
        pr_gate_enabled=pr_gate_enabled,
    )
    return build_persisted_mvp_runtime(
        engine=db_engine,
        content_store_path=tmp_path / "content",
        identity_provider=_identity_provider(),
        config=config,
        clock=clock,
        tracer=tracer,
        llm_gateway=gateway or VariantDeterministicGateway(),
        llm_generation=LlmGenerationConfig(temperature=0.0, max_output_tokens=4096),
    )


def _drive(
    mvp: MvpRuntime,
    clock: MutableClock,
    *,
    repository_id: int,
    issue_number: int,
    predicate: Callable[[Any], bool],
    max_cycles: int = 800,
) -> Any:
    last_view = None
    for _ in range(max_cycles):
        clock.advance(2)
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


def _reject_pending(mvp: MvpRuntime, clock: MutableClock, key: str) -> None:
    assert mvp.human_approval is not None
    pending = mvp.human_approval.list_pending_requests("alice")
    assert len(pending) == 1
    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=pending[0].id,
            operator_id="alice",
            decision=DecisionOutcome.REJECTED,
            comment="changes required before PR",
            idempotency_key=key,
        )
    )


def _rows(db_engine: Engine, statement: Any) -> list[Any]:
    with db_engine.connect() as connection:
        return list(connection.execute(statement).mappings().all())


def _count(db_engine: Engine, table: Any) -> int:
    with db_engine.connect() as connection:
        return int(connection.execute(select(func.count()).select_from(table)).scalar_one())


def _drive_to_pr_gate(mvp: MvpRuntime, clock: MutableClock, repository_id: int, issue_number: int) -> Any:
    _drive(
        mvp,
        clock,
        repository_id=repository_id,
        issue_number=issue_number,
        predicate=lambda view: view.state == "AWAITING_SPEC_APPROVAL",
    )
    _approve_pending(mvp, clock, f"{issue_number}-spec")
    _drive(
        mvp,
        clock,
        repository_id=repository_id,
        issue_number=issue_number,
        predicate=lambda view: view.state == "AWAITING_PLAN_APPROVAL",
    )
    _approve_pending(mvp, clock, f"{issue_number}-plan")
    return _drive(
        mvp,
        clock,
        repository_id=repository_id,
        issue_number=issue_number,
        predicate=lambda view: view.state in ("AWAITING_PR_APPROVAL", "COMPLETED", "FAILED", "ESCALATED"),
    )


def _recompute_proposal_hash(contract: PullRequestProposalContract) -> str:
    payload = contract.model_dump(mode="json")
    payload["schema_version"] = "1"
    return PullRequestProposal.from_payload(payload).content_hash()


def test_mvp5_full_pipeline_review_proposal_human_approval_push_and_pr(
    db_engine: Engine, tmp_path: Path, rsa_pem: str
) -> None:
    source = _init_source_repo(tmp_path / "source-e2e")
    bare = _clone_bare(source, tmp_path / "remote.git")
    state = FakeGitHubState(bare_repo=bare)
    clock = MutableClock()
    tracer = RecordingTracer()
    mvp = _mvp5_runtime(db_engine, tmp_path, source, bare, clock, state, rsa_pem, tracer=tracer)
    seed_workflow_requested(db_engine, clock.now(), repository_id=801, issue_number=1, correlation_id="corr-mvp5")
    view = _drive_to_pr_gate(mvp, clock, 801, 1)
    assert view.state == "AWAITING_PR_APPROVAL"
    assert state.create_post_count == 0
    assert state.prs == {}
    assert state.merge_calls == 0
    assert _count(db_engine, pull_requests) == 0
    workspace = mvp.mvp4_components.workspace_service.get_workspace(view.id) if mvp.mvp4_components else None
    assert workspace is not None and workspace.head_commit_sha is not None
    head_sha = workspace.head_commit_sha
    assert state.branch_sha(f"specflow/{view.id}") is None

    assert mvp.human_approval is not None
    pending = mvp.human_approval.list_pending_requests("alice")
    assert len(pending) == 1
    pr_request = pending[0]
    assert pr_request.gate_type is GateType.PR
    assert pr_request.proposal is not None
    assert pr_request.proposal.repository_full_name == "org/sample"
    assert pr_request.proposal.source_branch == f"specflow/{view.id}"
    assert pr_request.proposal.base_branch == "main"
    assert pr_request.proposal.commit_sha == head_sha
    expected_hash = _recompute_proposal_hash(pr_request.proposal)
    assert pr_request.proposal_hash == expected_hash
    assert pr_request.proposal.title.startswith("SpecFlow change")
    assert pr_request.proposal.body

    db_requests = _rows(
        db_engine,
        select(approval_requests).where(approval_requests.c.id == pr_request.id),
    )
    assert len(db_requests) == 1
    stored = db_requests[0]
    assert stored["proposal_hash"] == expected_hash
    assert stored["proposal_repository_full_name"] == "org/sample"
    assert stored["proposal_source_branch"] == f"specflow/{view.id}"
    assert stored["proposal_base_branch"] == "main"
    assert stored["proposal_commit_sha"] == head_sha
    assert stored["proposal_title"] == pr_request.proposal.title
    assert stored["proposal_body"] == pr_request.proposal.body
    assert isinstance(stored["proposal"], dict)

    reports = _rows(db_engine, select(review_reports).order_by(review_reports.c.created_at))
    assert len(reports) == 1
    assert reports[0]["status"] == "APPROVED"
    assert reports[0]["reviewed_commit_sha"] == head_sha
    assert reports[0]["proposal_hash"] == expected_hash

    # Auto-approbation refusée même avec une identité locale privilégiée.
    with pytest.raises(UnauthorizedOperatorError):
        mvp.human_approval.decide(
            DecideApprovalCommand(
                request_id=pr_request.id,
                operator_id="workflow_orchestrator",
                decision=DecisionOutcome.APPROVED,
                comment="self approval attempt",
                idempotency_key="self-approve-1",
            )
        )
    assert len(mvp.human_approval.list_pending_requests("alice")) == 1
    assert state.create_post_count == 0

    clock.advance(1)
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=pr_request.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="PR approuvée",
            idempotency_key="approve-pr-mvp5",
        )
    )
    completed = _drive(
        mvp,
        clock,
        repository_id=801,
        issue_number=1,
        predicate=lambda v: v.state in ("COMPLETED", "FAILED", "ESCALATED", "CANCELLED"),
    )
    assert completed.state == "COMPLETED"
    assert completed.terminal_reason == "pull_request_created"
    step_names = [step.step_name for step in completed.steps]
    assert step_names.count("review") == 1
    assert step_names.count("create_pr") == 1
    assert state.create_post_count == 1
    assert len(state.prs) == 1
    assert state.merge_calls == 0
    assert state.branch_sha(f"specflow/{completed.id}") == head_sha

    pr_rows = _rows(db_engine, select(pull_requests))
    assert len(pr_rows) == 1
    pr_row = pr_rows[0]
    assert pr_row["state"] == "OPEN"
    assert pr_row["repository_full_name"] == "org/sample"
    assert pr_row["source_branch"] == f"specflow/{completed.id}"
    assert pr_row["base_branch"] == "main"
    assert pr_row["commit_sha"] == head_sha
    assert pr_row["proposal_hash"] == expected_hash
    assert pr_row["github_pr_number"] == 1
    assert pr_row["github_pr_id"] == 5001
    assert pr_row["github_url"] == "https://github.com/org/sample/pull/1"
    assert pr_row["idempotency_key"].startswith("pr:")
    assert _count(db_engine, pull_request_events) >= 2
    events = [row["event_type"] for row in _rows(db_engine, select(pull_request_events))]
    assert "pr_created" in events

    workspace_after = mvp.mvp4_components.workspace_service.get_workspace(completed.id) if mvp.mvp4_components else None
    assert workspace_after is not None and workspace_after.status == "COMPLETED"
    approval_rows = _rows(db_engine, select(approval_requests.c.status).where(approval_requests.c.gate_type == "PR"))
    assert [str(row["status"]) for row in approval_rows] == ["APPROVED"]

    span_names = {record.name for record in tracer.records}
    assert {
        "review.execute",
        "pr.proposal.prepare",
        "pr.approval.verify",
        "github.branch.push",
        "github.pr.ensure",
        "pr.create_or_reconcile",
        "github.auth.token",
    } <= span_names
    assert state.installation_token not in repr(pr_rows)
    assert "PRIVATE KEY" not in repr(span_names)
    # Aucun secret dans les traces techniques enregistrées.
    for record in tracer.records:
        assert state.installation_token not in repr(record.attributes)
        assert rsa_pem.splitlines()[1] not in repr(record.attributes)


def test_mvp5_review_changes_requested_creates_correction_and_new_proposal(
    db_engine: Engine, tmp_path: Path, rsa_pem: str
) -> None:
    source = _init_source_repo(tmp_path / "source-review")
    bare = _clone_bare(source, tmp_path / "remote-review.git")
    state = FakeGitHubState(bare_repo=bare)
    clock = MutableClock()
    mvp = _mvp5_runtime(
        db_engine,
        tmp_path,
        source,
        bare,
        clock,
        state,
        rsa_pem,
        gateway=VariantDeterministicGateway(review_changes=1),
        repository_id=802,
    )
    seed_workflow_requested(db_engine, clock.now(), repository_id=802, issue_number=2, correlation_id="corr-review")
    view = _drive_to_pr_gate(mvp, clock, 802, 2)
    assert view.state == "AWAITING_PR_APPROVAL"
    review_steps = [step for step in view.steps if step.step_name == "review"]
    assert len(review_steps) >= 2
    reports = _rows(db_engine, select(review_reports).order_by(review_reports.c.created_at))
    statuses = [row["status"] for row in reports]
    assert statuses[0] == "CHANGES_REQUESTED"
    assert "APPROVED" in statuses
    assert _count(db_engine, pull_requests) == 0
    assert state.create_post_count == 0
    assert mvp.human_approval is not None
    pending = mvp.human_approval.list_pending_requests("alice")
    assert len(pending) == 1 and pending[0].proposal is not None
    _approve_pending(mvp, clock, "review-approve-pr")
    completed = _drive(
        mvp,
        clock,
        repository_id=802,
        issue_number=2,
        predicate=lambda v: v.state in ("COMPLETED", "FAILED", "ESCALATED", "CANCELLED"),
    )
    assert completed.state == "COMPLETED"
    assert state.create_post_count == 1
    assert state.merge_calls == 0


def test_mvp5_pr_rejection_correction_requires_new_proposal_and_approval(
    db_engine: Engine, tmp_path: Path, rsa_pem: str
) -> None:
    source = _init_source_repo(tmp_path / "source-reject")
    bare = _clone_bare(source, tmp_path / "remote-reject.git")
    state = FakeGitHubState(bare_repo=bare)
    clock = MutableClock()
    mvp = _mvp5_runtime(db_engine, tmp_path, source, bare, clock, state, rsa_pem, repository_id=803)
    seed_workflow_requested(db_engine, clock.now(), repository_id=803, issue_number=3, correlation_id="corr-reject")
    view = _drive_to_pr_gate(mvp, clock, 803, 3)
    assert view.state == "AWAITING_PR_APPROVAL"
    assert mvp.human_approval is not None
    first = mvp.human_approval.list_pending_requests("alice")
    assert len(first) == 1 and first[0].proposal is not None
    first_proposal_hash = first[0].proposal_hash
    assert first_proposal_hash is not None
    _reject_pending(mvp, clock, "reject-pr-1")
    second_view = _drive(
        mvp,
        clock,
        repository_id=803,
        issue_number=3,
        predicate=lambda v: (
            v.state == "AWAITING_PR_APPROVAL"
            and len(mvp.human_approval.list_pending_requests("alice")) == 1
            and mvp.human_approval.list_pending_requests("alice")[0].proposal_hash != first_proposal_hash
        ),
    )
    assert second_view.state == "AWAITING_PR_APPROVAL"
    second = mvp.human_approval.list_pending_requests("alice")
    assert len(second) == 1 and second[0].proposal is not None
    assert second[0].id != first[0].id
    assert second[0].proposal_hash != first_proposal_hash
    assert state.create_post_count == 0
    assert _count(db_engine, pull_requests) == 0
    _approve_pending(mvp, clock, "approve-pr-2")
    completed = _drive(
        mvp,
        clock,
        repository_id=803,
        issue_number=3,
        predicate=lambda v: v.state in ("COMPLETED", "FAILED", "ESCALATED", "CANCELLED"),
    )
    assert completed.state == "COMPLETED"
    assert state.create_post_count == 1
    rows = _rows(db_engine, select(pull_requests))
    assert len(rows) == 1
    assert rows[0]["proposal_hash"] == second[0].proposal_hash
    statuses = [
        str(row["status"])
        for row in _rows(
            db_engine,
            select(approval_requests.c.status)
            .where(approval_requests.c.gate_type == "PR")
            .order_by(approval_requests.c.created_at),
        )
    ]
    assert statuses == ["REJECTED", "APPROVED"]


def test_mvp5_ambiguous_pr_create_is_reconciled_without_duplicate_after_retry(
    db_engine: Engine, tmp_path: Path, rsa_pem: str
) -> None:
    source = _init_source_repo(tmp_path / "source-ambiguous")
    bare = _clone_bare(source, tmp_path / "remote-ambiguous.git")
    state = FakeGitHubState(bare_repo=bare, fail_create_after_store_times=1)
    clock = MutableClock()
    mvp = _mvp5_runtime(db_engine, tmp_path, source, bare, clock, state, rsa_pem, repository_id=804)
    seed_workflow_requested(db_engine, clock.now(), repository_id=804, issue_number=4, correlation_id="corr-ambiguous")
    assert _drive_to_pr_gate(mvp, clock, 804, 4).state == "AWAITING_PR_APPROVAL"
    _approve_pending(mvp, clock, "approve-ambiguous-pr")
    completed = _drive(
        mvp,
        clock,
        repository_id=804,
        issue_number=4,
        predicate=lambda v: v.state in ("COMPLETED", "FAILED", "ESCALATED", "CANCELLED"),
    )
    assert completed.state == "COMPLETED"
    assert state.create_post_count == 1
    assert len(state.prs) == 1
    assert state.merge_calls == 0
    rows = _rows(db_engine, select(pull_requests))
    assert len(rows) == 1
    assert rows[0]["state"] == "OPEN"
    assert rows[0]["github_pr_number"] == 1
    assert rows[0]["attempts"] >= 2
    events = [row["event_type"] for row in _rows(db_engine, select(pull_request_events))]
    assert "pr_attempt_failed" in events
    assert "pr_reconciled" in events


def test_mvp5_push_failure_fails_without_creating_pull_request(db_engine: Engine, tmp_path: Path, rsa_pem: str) -> None:
    source = _init_source_repo(tmp_path / "source-pushfail")
    bare = _clone_bare(source, tmp_path / "remote-pushfail.git")
    state = FakeGitHubState(bare_repo=bare)
    clock = MutableClock()
    mvp = _mvp5_runtime(
        db_engine,
        tmp_path,
        source,
        bare,
        clock,
        state,
        rsa_pem,
        push_remote_url=str(tmp_path / "missing-remote.git"),
        repository_id=805,
    )
    seed_workflow_requested(db_engine, clock.now(), repository_id=805, issue_number=5, correlation_id="corr-pushfail")
    assert _drive_to_pr_gate(mvp, clock, 805, 5).state == "AWAITING_PR_APPROVAL"
    _approve_pending(mvp, clock, "approve-pushfail-pr")
    final = _drive(
        mvp,
        clock,
        repository_id=805,
        issue_number=5,
        predicate=lambda v: v.state in ("COMPLETED", "FAILED", "ESCALATED", "CANCELLED"),
    )
    assert final.state == "FAILED"
    assert state.create_post_count == 0
    assert state.prs == {}
    assert _count(db_engine, pull_requests) == 0


def test_mvp5_workspace_change_after_approval_invalidates_approval_and_requires_new_one(
    db_engine: Engine, tmp_path: Path, rsa_pem: str
) -> None:
    source = _init_source_repo(tmp_path / "source-stale")
    bare = _clone_bare(source, tmp_path / "remote-stale.git")
    state = FakeGitHubState(bare_repo=bare)
    clock = MutableClock()
    mvp = _mvp5_runtime(db_engine, tmp_path, source, bare, clock, state, rsa_pem, repository_id=806)
    seed_workflow_requested(db_engine, clock.now(), repository_id=806, issue_number=6, correlation_id="corr-stale")
    view = _drive_to_pr_gate(mvp, clock, 806, 6)
    assert view.state == "AWAITING_PR_APPROVAL"
    assert mvp.human_approval is not None
    pending = mvp.human_approval.list_pending_requests("alice")
    assert len(pending) == 1
    first_request = pending[0]
    assert first_request.proposal is not None
    first_hash = first_request.proposal_hash
    workspace = mvp.mvp4_components.workspace_service.get_workspace(view.id) if mvp.mvp4_components else None
    assert workspace is not None
    mvp.human_approval.decide(
        DecideApprovalCommand(
            request_id=first_request.id,
            operator_id="alice",
            decision=DecisionOutcome.APPROVED,
            comment="approved before modification",
            idempotency_key="approve-stale-1",
        )
    )
    # Modification externe du workspace après approbation : le SHA/head change.
    assert mvp.mvp4_components is not None
    from specflow.code_repository.application.contracts import CommitWorkspaceCommand

    mvp.mvp4_components.workspace_service.write_file(
        workspace.id, "src/late_change.py", "LATE = True\n", create_only=False
    )
    late_commit = mvp.mvp4_components.workspace_service.commit_workspace(
        CommitWorkspaceCommand(
            workflow_run_id=view.id,
            message="Late modification after PR approval",
            task_keys=("TASK-001",),
            agent_role="human",
            idempotency_key="late-change-after-approval",
        )
    )
    assert late_commit.commit_sha != first_request.proposal.commit_sha
    new_view = _drive(
        mvp,
        clock,
        repository_id=806,
        issue_number=6,
        predicate=lambda v: (
            v.state == "AWAITING_PR_APPROVAL"
            and len(mvp.human_approval.list_pending_requests("alice")) == 1
            and mvp.human_approval.list_pending_requests("alice")[0].proposal_hash != first_hash
        ),
    )
    assert new_view.state == "AWAITING_PR_APPROVAL"
    assert state.create_post_count == 0
    assert _count(db_engine, pull_requests) == 0
    new_pending = mvp.human_approval.list_pending_requests("alice")
    assert len(new_pending) == 1 and new_pending[0].proposal is not None
    assert new_pending[0].proposal.commit_sha != first_request.proposal.commit_sha
    assert new_pending[0].proposal_hash != first_hash


def test_mvp5_approval_service_refuses_proposal_hash_mismatch(db_engine: Engine, tmp_path: Path, rsa_pem: str) -> None:
    source = _init_source_repo(tmp_path / "source-hash")
    bare = _clone_bare(source, tmp_path / "remote-hash.git")
    state = FakeGitHubState(bare_repo=bare)
    clock = MutableClock()
    mvp = _mvp5_runtime(db_engine, tmp_path, source, bare, clock, state, rsa_pem)
    assert mvp.human_approval is not None
    contract = PullRequestProposalContract(
        repository_full_name="org/sample",
        installation_id=1,
        source_branch="specflow/test-run",
        base_branch="main",
        commit_sha="b" * 40,
        title="Title",
        body="Body",
        issue_number=1,
        artifact_references=("a",),
        task_references=("t",),
        test_references=("test",),
        evidence_references=("ev",),
    )
    with pytest.raises(InvalidApprovalRequestError):
        mvp.human_approval.create_request(
            CreateApprovalRequestCommand(
                workflow_run_id=UUID("00000000-0000-0000-0000-000000000001"),
                workflow_step_name="review",
                gate_type=GateType.PR,
                correlation_id="corr-hash",
                idempotency_key="approval-hash-mismatch",
                proposal=contract,
                proposal_hash="sha256:" + "0" * 64,
            )
        )


def test_mvp5_pr_gate_disabled_creates_pr_without_pr_approval_request(
    db_engine: Engine, tmp_path: Path, rsa_pem: str
) -> None:
    source = _init_source_repo(tmp_path / "source-nogate")
    bare = _clone_bare(source, tmp_path / "remote-nogate.git")
    state = FakeGitHubState(bare_repo=bare)
    clock = MutableClock()
    mvp = _mvp5_runtime(
        db_engine,
        tmp_path,
        source,
        bare,
        clock,
        state,
        rsa_pem,
        repository_id=807,
        pr_gate_enabled=False,
    )
    seed_workflow_requested(db_engine, clock.now(), repository_id=807, issue_number=7, correlation_id="corr-nogate")
    _drive(
        mvp,
        clock,
        repository_id=807,
        issue_number=7,
        predicate=lambda v: v.state == "AWAITING_SPEC_APPROVAL",
    )
    _approve_pending(mvp, clock, "nogate-spec")
    _drive(
        mvp,
        clock,
        repository_id=807,
        issue_number=7,
        predicate=lambda v: v.state == "AWAITING_PLAN_APPROVAL",
    )
    _approve_pending(mvp, clock, "nogate-plan")
    completed = _drive(
        mvp,
        clock,
        repository_id=807,
        issue_number=7,
        predicate=lambda v: v.state in ("COMPLETED", "FAILED", "ESCALATED", "CANCELLED"),
    )
    assert completed.state == "COMPLETED"
    assert state.create_post_count == 1
    assert state.merge_calls == 0
    pr_requests = _rows(db_engine, select(approval_requests.c.id).where(approval_requests.c.gate_type == "PR"))
    assert pr_requests == []
    pr_rows = _rows(db_engine, select(pull_requests))
    assert len(pr_rows) == 1 and pr_rows[0]["state"] == "OPEN"
