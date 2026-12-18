from __future__ import annotations

import os
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import httpx

from ..agent_execution.application.contracts import (
    AgentArtifactInput,
    AgentContext,
    AgentEvidenceInput,
    AgentInvocationError,
    AgentIssueContext,
    AgentPullRequest,
    AgentWorkspaceContext,
)
from ..agent_execution.application.runtime import AgentRuntime
from ..agent_execution.domain.value_objects import AgentArtifactType, AgentName, AgentStatus
from ..code_repository.application.workspace_service import RepositoryWorkspaceService
from ..github_integration.adapters.outbound.github.app_auth import CachingGitHubTokenProvider
from ..github_integration.adapters.outbound.github.jwt_signer import Rs256JwtSigner
from ..github_integration.adapters.outbound.github.push import CliGitBranchPublisher
from ..github_integration.adapters.outbound.github.rest_client import GitHubRestApi, GitHubRestConfig
from ..github_integration.adapters.outbound.persistence.outbound_uow import (
    SqlAlchemyPullRequestStoreUnitOfWorkFactory,
)
from ..github_integration.adapters.outbound.persistence.repositories import (
    SqlAlchemyGitHubRepositoryRegistryAdapter,
    seed_registered_repositories,
)
from ..github_integration.application.outbound import (
    EnsurePullRequestCommand,
    GitHubOutboundLogger,
    GitHubPullRequestResult,
)
from ..github_integration.application.outbound_service import GitHubOutboundService
from ..github_integration.domain.errors import GitHubOutboundError
from ..github_integration.domain.model import RegisteredRepository
from ..github_integration.domain.value_objects import InstallationId, LabelName, RepositoryId
from ..human_approval.application.service import HumanApprovalService
from ..human_approval.domain.errors import InvalidApprovalRequestError
from ..human_approval.domain.value_objects import ApprovalStatus, PullRequestProposal
from ..quality_review.application.service import QualityReviewService
from ..shared.clock import Clock
from ..shared.ids import IdGenerator
from ..shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..specification.application.errors import ApplicationError
from ..workflow.application.contracts import StepExecutionRequest, StepExecutionResult, StepExecutorOutcome
from ..workflow.application.errors import SddOperationError, SddReferenceNotFoundError, SddUnavailableError
from ..workflow.application.ports import SddPort, StepExecutorPort
from .mvp4 import Mvp4Components, Mvp4Config, RegisteredRepositoryConfig


@dataclass(frozen=True, slots=True)
class GitHubRuntimeConfig:
    """Configuration GitHub App : secrets uniquement en mémoire/env, jamais persistés/loggés."""

    app_id: int
    private_key_pem: str = field(repr=False)
    api_base_url: str = "https://api.github.com"
    timeout_seconds: float = 15.0
    max_attempts: int = 3
    base_backoff_seconds: float = 1.0
    max_backoff_seconds: float = 30.0
    jitter_ratio: float = 0.2
    token_refresh_margin_seconds: int = 60
    push_git_binary: str = "git"
    push_timeout_seconds: float = 60.0
    transport: httpx.BaseTransport | None = field(default=None, repr=False, compare=False)
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False, compare=False)
    rng: random.Random | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.app_id <= 0:
            raise ValueError("GitHub App id must be positive")
        if not self.private_key_pem.strip():
            raise ValueError("GitHub App private key is required")


@dataclass(frozen=True, slots=True)
class Mvp5Config:
    github: GitHubRuntimeConfig


@dataclass(frozen=True, slots=True)
class Mvp5Components:
    github_service: GitHubOutboundService
    rest_api: GitHubRestApi
    token_provider: CachingGitHubTokenProvider
    publisher: CliGitBranchPublisher
    step_executor: Mvp5StepExecutor


def build_github_runtime_config_from_env(
    environ: Mapping[str, str] | None = None,
) -> GitHubRuntimeConfig:
    """Construit la configuration GitHub App depuis l'environnement (aucun secret par défaut)."""
    env = dict(os.environ if environ is None else environ)
    raw_app_id = env.get("SPECFLOW_GITHUB_APP_ID") or env.get("GITHUB_APP_ID")
    if not raw_app_id:
        raise ValueError("SPECFLOW_GITHUB_APP_ID is required for real GitHub App integration")
    try:
        app_id = int(raw_app_id)
    except ValueError as exc:
        raise ValueError("SPECFLOW_GITHUB_APP_ID must be an integer") from exc
    pem = env.get("SPECFLOW_GITHUB_APP_PRIVATE_KEY") or env.get("GITHUB_APP_PRIVATE_KEY")
    pem_path = env.get("SPECFLOW_GITHUB_APP_PRIVATE_KEY_PATH") or env.get("GITHUB_APP_PRIVATE_KEY_PATH")
    if not pem and pem_path:
        pem = Path(pem_path).read_text(encoding="utf-8")
    if not pem:
        raise ValueError("SPECFLOW_GITHUB_APP_PRIVATE_KEY or SPECFLOW_GITHUB_APP_PRIVATE_KEY_PATH is required")
    return GitHubRuntimeConfig(
        app_id=app_id,
        private_key_pem=pem.replace("\\n", "\n"),
        api_base_url=env.get("SPECFLOW_GITHUB_API_URL", "https://api.github.com"),
        timeout_seconds=_env_float(env, "SPECFLOW_GITHUB_TIMEOUT_SECONDS", 15.0),
        max_attempts=_env_int(env, "SPECFLOW_GITHUB_MAX_ATTEMPTS", 3),
        base_backoff_seconds=_env_float(env, "SPECFLOW_GITHUB_BASE_BACKOFF_SECONDS", 1.0),
        max_backoff_seconds=_env_float(env, "SPECFLOW_GITHUB_MAX_BACKOFF_SECONDS", 30.0),
        jitter_ratio=_env_float(env, "SPECFLOW_GITHUB_JITTER_RATIO", 0.2),
        token_refresh_margin_seconds=_env_int(env, "SPECFLOW_GITHUB_TOKEN_REFRESH_MARGIN_SECONDS", 60),
        push_git_binary=env.get("SPECFLOW_GITHUB_GIT_BINARY", "git"),
        push_timeout_seconds=_env_float(env, "SPECFLOW_GITHUB_PUSH_TIMEOUT_SECONDS", 60.0),
    )


def _env_int(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer") from exc


def _env_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number") from exc


def _issue_context(request: StepExecutionRequest) -> AgentIssueContext | None:
    raw = request.issue_context
    if not isinstance(raw, dict):
        return None
    labels_raw = raw.get("labels")
    labels = tuple(str(item)[:100] for item in labels_raw[:50]) if isinstance(labels_raw, list) else ()
    title = str(raw.get("title") or "")[:512]
    body = str(raw.get("body") or "")[:16000]
    html_url = raw.get("html_url")
    state = raw.get("state")
    repository_full_name = raw.get("repository_full_name")
    return AgentIssueContext(
        title=title,
        body=body,
        labels=labels,
        html_url=str(html_url)[:500] if isinstance(html_url, str) and html_url else None,
        state=str(state)[:32] if isinstance(state, str) and state else None,
        repository_full_name=(
            str(repository_full_name)[:200] if isinstance(repository_full_name, str) and repository_full_name else None
        ),
    )


class Mvp5StepExecutor:
    """Exécuteur MVP-5 : Review/PR réels, approbation liée et livraison GitHub contrôlée."""

    def __init__(
        self,
        *,
        base_executor: StepExecutorPort,
        runtime: AgentRuntime,
        sdd: SddPort,
        workspace_service: RepositoryWorkspaceService,
        quality_service: QualityReviewService,
        github_service: GitHubOutboundService,
        human_approval_service: HumanApprovalService | None,
        repositories: Mapping[int, RegisteredRepositoryConfig],
        pr_gate_enabled: bool,
        logger: GitHubOutboundLogger | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._base = base_executor
        self._runtime = runtime
        self._sdd = sdd
        self._workspace = workspace_service
        self._quality = quality_service
        self._github = github_service
        self._approvals = human_approval_service
        self._repositories = dict(repositories)
        self._pr_gate_enabled = pr_gate_enabled
        self._logger = logger
        self._tracer = tracer if tracer is not None else NoOpTracer()

    def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
        if request.step_name == "review":
            return self._execute_review(request)
        if request.step_name == "create_pr":
            return self._execute_create_pr(request)
        return self._base.execute(request)

    # ------------------------------------------------------------------ review

    def _execute_review(self, request: StepExecutionRequest) -> StepExecutionResult:
        with self._tracer.start_span(
            "review.execute",
            span_attributes(
                workflow_run_id=str(request.workflow_run_id),
                step_id=str(request.step_id),
                attempt=request.attempt,
            ),
        ) as span:
            view = self._workspace.get_workspace(request.workflow_run_id)
            if view is None or view.head_commit_sha is None:
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code="WORKSPACE_NOT_READY",
                    error_message="workspace or committed code change is missing",
                )
            if view.status not in ("READY", "ACTIVE", "COMPLETED"):
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code="WORKSPACE_NOT_READY",
                    error_message=f"workspace status is {view.status}",
                )
            head_sha = view.head_commit_sha
            try:
                context = self._build_context(request, AgentName.REVIEW, head_sha)
            except SddUnavailableError as exc:
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                    error_code="SDD_UNAVAILABLE",
                    error_message=str(exc),
                )
            except (SddReferenceNotFoundError, SddOperationError, ApplicationError) as exc:
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code="SDD_OPERATION_REJECTED",
                    error_message=str(exc),
                )
            except Exception as exc:
                return self._unexpected_error("review_context_failed", exc)
            try:
                result = self._runtime.invoke(context)
            except AgentInvocationError as exc:
                return StepExecutionResult(
                    outcome=(
                        StepExecutorOutcome.TRANSIENT_ERROR if exc.retryable else StepExecutorOutcome.PERMANENT_ERROR
                    ),
                    error_code=exc.error_code,
                    error_message=str(exc),
                    details={"error_code": exc.error_code, "retryable": exc.retryable},
                )
            report = result.review_report
            invocation = result.invocation.model_dump(mode="json") if result.invocation is not None else None
            if result.status is AgentStatus.FAILED:
                code = result.error_code or "REVIEW_FAILED"
                record_status: Literal["BLOCKED", "ERROR"] = "BLOCKED" if code == "REVIEW_BLOCKED" else "ERROR"
                self._record_review(
                    request,
                    status=record_status,
                    summary=result.summary,
                    reviewed_commit_sha=head_sha,
                    findings=[],
                    evidence_refs=[],
                    proposal=None,
                    proposal_hash=None,
                    invocation=invocation,
                )
                if code in ("REVIEW_EVIDENCE_MISMATCH", "REVIEWED_COMMIT_MISMATCH"):
                    return StepExecutionResult(
                        outcome=StepExecutorOutcome.NEEDS_CORRECTION,
                        error_code=code,
                        feedback=result.summary,
                        details={"review_error_code": code},
                    )
                if code == "REVIEW_BLOCKED":
                    return StepExecutionResult(
                        outcome=StepExecutorOutcome.NEEDS_CLARIFICATION,
                        error_code=code,
                        feedback=result.summary,
                    )
                if code == "REVIEW_ERROR":
                    return StepExecutionResult(
                        outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                        error_code=code,
                        error_message=result.summary,
                    )
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code=code,
                    error_message=result.summary,
                )
            if report is None:
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code="REVIEW_REPORT_MISSING",
                    error_message="review agent result has no review report",
                )
            if report.conclusion == "CHANGES_REQUESTED":
                findings = [item.model_dump(mode="json") for item in report.findings]
                self._record_review(
                    request,
                    status="CHANGES_REQUESTED",
                    summary=report.summary,
                    reviewed_commit_sha=report.reviewed_commit_sha or head_sha,
                    findings=findings,
                    evidence_refs=list(report.evidence_refs),
                    proposal=None,
                    proposal_hash=None,
                    invocation=invocation,
                )
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.NEEDS_CORRECTION,
                    error_code="CHANGES_REQUESTED",
                    feedback=report.summary,
                    details={
                        "review_report": report.model_dump(mode="json"),
                        "reviewed_commit_sha": report.reviewed_commit_sha or head_sha,
                    },
                )
            if report.conclusion != "PASS":
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code="REVIEW_REPORT_INVALID",
                    error_message="unsupported review conclusion",
                )
            span.set_attribute("review_status", "APPROVED")
            pr_context = context.model_copy(
                update={
                    "agent_name": AgentName.PR,
                    "invocation_id": f"{context.invocation_id}:pr-proposal",
                    "constraints": tuple(context.constraints) + ("proposal_preparation_only",),
                }
            )
            with self._tracer.start_span(
                "pr.proposal.prepare",
                span_attributes(
                    workflow_run_id=str(request.workflow_run_id),
                    step_id=str(request.step_id),
                    attempt=request.attempt,
                    commit_sha=head_sha,
                ),
            ) as pr_span:
                try:
                    pr_result = self._runtime.invoke(pr_context)
                except AgentInvocationError as exc:
                    return StepExecutionResult(
                        outcome=(
                            StepExecutorOutcome.TRANSIENT_ERROR
                            if exc.retryable
                            else StepExecutorOutcome.PERMANENT_ERROR
                        ),
                        error_code=exc.error_code,
                        error_message=str(exc),
                    )
                if pr_result.status is not AgentStatus.OK or pr_result.pull_request is None:
                    code = pr_result.error_code or "PR_PROPOSAL_FAILED"
                    self._record_review(
                        request,
                        status="ERROR",
                        summary=f"PR proposal preparation failed: {pr_result.summary}",
                        reviewed_commit_sha=head_sha,
                        findings=[],
                        evidence_refs=list(report.evidence_refs),
                        proposal=None,
                        proposal_hash=None,
                        invocation=invocation,
                    )
                    return StepExecutionResult(
                        outcome=StepExecutorOutcome.PERMANENT_ERROR,
                        error_code=code,
                        error_message=pr_result.summary,
                    )
                try:
                    proposal = self._proposal_from_result(request, pr_result.pull_request)
                except (InvalidApprovalRequestError, ValueError) as exc:
                    return StepExecutionResult(
                        outcome=StepExecutorOutcome.PERMANENT_ERROR,
                        error_code="PR_PROPOSAL_INVALID",
                        error_message=str(exc),
                    )
                proposal_payload = proposal.to_payload()
                proposal_hash = proposal.content_hash()
                proposal_payload["proposal_hash"] = proposal_hash
                pr_invocation = (
                    pr_result.invocation.model_dump(mode="json") if pr_result.invocation is not None else None
                )
                combined_invocation = {"review": invocation, "pr_proposal": pr_invocation}
                self._record_review(
                    request,
                    status="APPROVED",
                    summary=report.summary,
                    reviewed_commit_sha=report.reviewed_commit_sha or head_sha,
                    findings=[item.model_dump(mode="json") for item in report.findings],
                    evidence_refs=list(report.evidence_refs),
                    proposal=proposal_payload,
                    proposal_hash=proposal_hash,
                    invocation=combined_invocation,
                )
                pr_span.set_attribute("proposal_hash", proposal_hash)
                span.set_attribute("proposal_hash", proposal_hash)
            return StepExecutionResult(
                outcome=StepExecutorOutcome.SUCCEEDED,
                executor_ref=f"llm:review:{request.step_name}:{request.attempt}",
                details={
                    "review_report": report.model_dump(mode="json"),
                    "reviewed_commit_sha": report.reviewed_commit_sha or head_sha,
                    "pr_proposal": proposal_payload,
                    "invocation": combined_invocation,
                },
            )

    def _proposal_from_result(
        self, request: StepExecutionRequest, pull_request: AgentPullRequest
    ) -> PullRequestProposal:
        repository = self._repositories.get(request.repository_id)
        if repository is None:
            raise InvalidApprovalRequestError("repository is not configured for MVP-5 GitHub delivery")
        if repository.github_installation_id is None:
            raise InvalidApprovalRequestError("repository has no GitHub App installation id")
        return PullRequestProposal(
            repository_full_name=repository.full_name,
            installation_id=repository.github_installation_id,
            source_branch=pull_request.head_branch,
            base_branch=pull_request.base_branch,
            commit_sha=pull_request.commit_sha.lower(),
            title=pull_request.title,
            body=pull_request.body,
            issue_number=request.issue_number,
            artifact_references=tuple(pull_request.artifact_references),
            task_references=tuple(pull_request.task_references),
            test_references=tuple(pull_request.test_references),
            evidence_references=tuple(pull_request.evidence_references),
            architecture_decisions=tuple(pull_request.architecture_decisions),
        )

    def _record_review(
        self,
        request: StepExecutionRequest,
        *,
        status: Literal["APPROVED", "CHANGES_REQUESTED", "BLOCKED", "ERROR"],
        summary: str,
        reviewed_commit_sha: str,
        findings: list[dict[str, Any]],
        evidence_refs: list[str],
        proposal: dict[str, Any] | None,
        proposal_hash: str | None,
        invocation: dict[str, Any] | None,
    ) -> None:
        self._quality.record_review_report(
            workflow_run_id=request.workflow_run_id,
            workflow_step_id=request.step_id,
            attempt=request.attempt,
            status=status,
            summary=summary[:4000],
            reviewed_commit_sha=reviewed_commit_sha,
            findings=findings,
            evidence_refs=evidence_refs,
            proposal=proposal,
            proposal_hash=proposal_hash,
            invocation=invocation,
        )

    # ---------------------------------------------------------------- PR create

    def _execute_create_pr(self, request: StepExecutionRequest) -> StepExecutionResult:
        with self._tracer.start_span(
            "pr.create_or_reconcile",
            span_attributes(
                workflow_run_id=str(request.workflow_run_id),
                step_id=str(request.step_id),
                attempt=request.attempt,
            ),
        ) as span:
            view = self._workspace.get_workspace(request.workflow_run_id)
            if view is None or view.head_commit_sha is None:
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code="WORKSPACE_NOT_READY",
                    error_message="workspace or committed code change is missing",
                )
            info = self._workspace.get_execution_info(view.id)
            if info is None or not info.clean:
                return self._pr_approval_invalidated(
                    "PR_APPROVAL_STALE",
                    "workspace has uncommitted changes or unexpected Git state after approval",
                )
            repository = self._repositories.get(request.repository_id)
            if repository is None or repository.github_installation_id is None:
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.PERMANENT_ERROR,
                    error_code="GITHUB_REPOSITORY_NOT_ALLOWED",
                    error_message="repository is not configured for GitHub PR delivery",
                )
            base_branch = repository.pr_base_branch or repository.default_branch
            reports = self._quality.list_review_reports(request.workflow_run_id)
            latest = reports[-1] if reports else None
            if (
                latest is None
                or latest.status != "APPROVED"
                or latest.proposal is None
                or latest.proposal_hash is None
                or latest.reviewed_commit_sha.lower() != view.head_commit_sha.lower()
            ):
                return self._pr_approval_invalidated(
                    "PR_APPROVAL_STALE",
                    "no approved review bound to the current workspace commit exists",
                )
            try:
                proposal = PullRequestProposal.from_payload(dict(latest.proposal))
            except InvalidApprovalRequestError as exc:
                return self._pr_approval_invalidated("PR_APPROVAL_STALE", str(exc))
            proposal_hash = proposal.content_hash()
            if (
                latest.proposal_hash != proposal_hash
                or proposal.commit_sha != view.head_commit_sha
                or proposal.source_branch != view.branch_name
                or proposal.repository_full_name != repository.full_name
                or proposal.installation_id != repository.github_installation_id
                or proposal.base_branch != base_branch
            ):
                return self._pr_approval_invalidated(
                    "PR_APPROVAL_STALE",
                    "approved proposal no longer matches repository, branch or commit",
                )
            with self._tracer.start_span(
                "pr.approval.verify",
                span_attributes(
                    workflow_run_id=str(request.workflow_run_id),
                    proposal_hash=proposal_hash,
                    commit_sha=proposal.commit_sha,
                ),
            ) as approval_span:
                if self._pr_gate_enabled:
                    if self._approvals is None:
                        return StepExecutionResult(
                            outcome=StepExecutorOutcome.PERMANENT_ERROR,
                            error_code="APPROVAL_SERVICE_UNAVAILABLE",
                            error_message="human approval service is required for PR gate",
                        )
                    states = self._approvals.list_pr_approvals(request.workflow_run_id)
                    matching = [state for state in states if state.proposal_hash == proposal_hash]
                    approved = [
                        state
                        for state in matching
                        if state.status is ApprovalStatus.APPROVED
                        and state.decided_by is not None
                        and state.decided_at is not None
                        and state.decided_by != state.requested_by
                    ]
                    if not approved:
                        error_code = "PR_APPROVAL_STALE" if states else "PR_APPROVAL_REQUIRED"
                        return self._pr_approval_invalidated(
                            error_code,
                            "human PR approval is missing, rejected or bound to a different proposal",
                        )
                approval_span.set_attribute("approval_valid", True)
            command = EnsurePullRequestCommand(
                workflow_run_id=request.workflow_run_id,
                workflow_step_id=request.step_id,
                attempt=request.attempt,
                repository_id=request.repository_id,
                title=proposal.title,
                body=proposal.body,
                source_branch=proposal.source_branch,
                base_branch=proposal.base_branch,
                commit_sha=proposal.commit_sha,
                proposal_hash=proposal_hash,
                idempotency_key=f"pr:{request.workflow_run_id}:{proposal.commit_sha}:{proposal_hash}",
                workspace_path=info.host_path,
            )
            try:
                result = self._github.ensure_pull_request(command)
            except GitHubOutboundError as exc:
                if exc.permanent:
                    return StepExecutionResult(
                        outcome=StepExecutorOutcome.PERMANENT_ERROR,
                        error_code=exc.error_code,
                        error_message=str(exc)[:500],
                        details={"github_error_code": exc.error_code, "retryable": False},
                    )
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                    error_code=exc.error_code,
                    error_message=str(exc)[:500],
                    details={"github_error_code": exc.error_code, "retryable": True},
                )
            except Exception as exc:
                return self._unexpected_error("github_pr_ensure_failed", exc)
            try:
                self._workspace.complete_workspace(request.workflow_run_id)
            except Exception as exc:
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                    error_code="PR_WORKSPACE_COMPLETION_FAILED",
                    error_message=type(exc).__name__,
                    details={"retryable": True},
                )
            pr_details = self._pr_details(result, proposal_hash)
            span.set_attribute("pr_number", result.record.github_pr_number or 0)
            span.set_attribute("outcome", "created" if result.created else "reconciled")
            return StepExecutionResult(
                outcome=StepExecutorOutcome.SUCCEEDED,
                executor_ref=f"github:pr:{result.record.github_pr_number}",
                details={
                    "pull_request": pr_details,
                    "proposal_hash": proposal_hash,
                    "created": result.created,
                    "reconciled": result.reconciled,
                    "branch_pushed": result.branch_pushed,
                },
            )

    @staticmethod
    def _pr_details(result: GitHubPullRequestResult, proposal_hash: str) -> dict[str, Any]:
        record = result.record
        return {
            "github_pr_id": record.github_pr_id,
            "github_pr_number": record.github_pr_number,
            "github_url": record.github_url,
            "repository_full_name": record.repository_full_name,
            "source_branch": record.source_branch,
            "base_branch": record.base_branch,
            "commit_sha": record.commit_sha,
            "proposal_hash": proposal_hash,
            "state": record.state,
            "idempotency_key": record.idempotency_key,
            "created": result.created,
            "reconciled": result.reconciled,
            "branch_pushed": result.branch_pushed,
        }

    def _pr_approval_invalidated(self, error_code: str, message: str) -> StepExecutionResult:
        if self._logger is not None:
            self._logger.warning("pr_approval_invalidated", error_code=error_code, reason=message)
        return StepExecutionResult(
            outcome=StepExecutorOutcome.NEEDS_CORRECTION,
            error_code=error_code,
            feedback=message,
            details={"retry_requires_new_review_and_approval": True},
        )

    def _unexpected_error(self, event: str, exc: Exception) -> StepExecutionResult:
        if self._logger is not None:
            self._logger.error(event, error_type=type(exc).__name__)
        return StepExecutionResult(
            outcome=StepExecutorOutcome.TRANSIENT_ERROR,
            error_code="MVP5_EXECUTION_ERROR",
            error_message=type(exc).__name__,
            details={"retryable": True},
        )

    # ----------------------------------------------------------------- context

    def _build_context(self, request: StepExecutionRequest, agent_name: AgentName, head_sha: str) -> AgentContext:
        view = self._workspace.get_workspace(request.workflow_run_id)
        if view is None or view.base_commit_sha is None or view.head_commit_sha is None:
            raise RuntimeError("workspace snapshot unavailable")
        snapshots = self._sdd.list_artifacts(request.scope_id)
        artifacts: list[AgentArtifactInput] = []
        for snapshot in snapshots:
            artifact_type = AgentArtifactType(snapshot.artifact_type)
            content = self._sdd.get_artifact_content(snapshot.artifact_id, snapshot.version)
            artifacts.append(
                AgentArtifactInput(
                    artifact_type=artifact_type,
                    artifact_id=snapshot.artifact_id,
                    version_id=snapshot.version_id,
                    version=snapshot.version,
                    content_hash=snapshot.content_hash,
                    schema_version=snapshot.schema_version,
                    status=snapshot.status,
                    freshness=snapshot.freshness,
                    approval_valid=snapshot.approval_valid,
                    usable=snapshot.usable,
                    revision=snapshot.revision,
                    content=content,
                )
            )
        repository = self._repositories.get(request.repository_id)
        base_branch = (
            repository.pr_base_branch
            if repository is not None and repository.pr_base_branch
            else (repository.default_branch if repository is not None else view.base_branch)
        )
        diff = self._workspace.get_workspace_diff(request.workflow_run_id, max_chars=60_000)
        tests = self._quality.list_test_runs(request.workflow_run_id)
        evidence: list[AgentEvidenceInput] = []
        for run in tests:
            outcome = str(run.outcome.value) if hasattr(run.outcome, "value") else str(run.outcome)
            evidence.append(
                AgentEvidenceInput(
                    kind="TEST",
                    external_id=run.test_external_id,
                    external_version=run.commit_sha,
                    content_hash=run.test_content_hash,
                    source_context="quality_review",
                    commit_sha=run.commit_sha,
                    outcome=outcome,  # type: ignore[arg-type]
                    summary=run.summary[:500],
                )
            )
            evidence.append(
                AgentEvidenceInput(
                    kind="EVIDENCE",
                    external_id=run.evidence_external_id,
                    external_version=run.commit_sha,
                    content_hash=run.evidence_content_hash,
                    source_context="quality_review",
                    commit_sha=run.commit_sha,
                    outcome=outcome,  # type: ignore[arg-type]
                    summary=run.summary[:500],
                )
            )
        workspace_context = AgentWorkspaceContext(
            workspace_id=view.id,
            repository_id=max(1, view.repository_id),
            branch_name=view.branch_name,
            base_commit_sha=view.base_commit_sha,
            head_commit_sha=head_sha,
            base_branch=base_branch,
        )
        return AgentContext(
            invocation_id=f"{request.workflow_run_id}:{request.step_name}:{request.attempt}:{agent_name.value}",
            workflow_run_id=request.workflow_run_id,
            step_id=request.step_id,
            step_name=request.step_name,
            attempt=request.attempt,
            agent_name=agent_name,
            scope_id=request.scope_id,
            correlation_id=request.correlation_id,
            repository_id=request.repository_id if request.repository_id > 0 else 1,
            issue_number=request.issue_number if request.issue_number > 0 else 1,
            artifacts=tuple(artifacts),
            issue=_issue_context(request),
            workspace=workspace_context,
            workspace_diff=diff,
            evidence=tuple(evidence),
            feedback=request.feedback,
            constraints=("bounded_context", "read_only_inputs", "sequential_single_agent", "no_tools"),
            locale="fr",
        )


def _seed_github_allowlist(
    engine: Any,
    repositories: tuple[RegisteredRepositoryConfig, ...],
    *,
    now: datetime,
) -> None:
    registered: list[RegisteredRepository] = []
    for repository in repositories:
        if not repository.active:
            continue
        if repository.github_installation_id is None:
            raise ValueError(f"repository {repository.full_name!r} requires github_installation_id for MVP-5")
        if repository.github_owner or repository.github_repo:
            if not repository.github_owner or not repository.github_repo:
                raise ValueError("github_owner and github_repo must be provided together")
            if f"{repository.github_owner}/{repository.github_repo}" != repository.full_name:
                raise ValueError("github_owner/github_repo must match repository full_name")
        base_branch = repository.pr_base_branch or repository.default_branch
        registered.append(
            RegisteredRepository(
                repository_id=RepositoryId(repository.repository_id),
                installation_id=InstallationId(repository.github_installation_id),
                full_name=repository.full_name,
                default_branch=base_branch,
                activation_label=LabelName("specflow"),
                active=repository.active,
                policy_version="mvp-5-github@v1",
                push_remote_url=repository.push_remote_url,
                pr_enabled=repository.pr_enabled,
            )
        )
    seed_registered_repositories(engine, registered, now=now)


def build_mvp5_components(
    *,
    engine: Any,
    config: Mvp5Config,
    mvp4_config: Mvp4Config,
    pr_gate_enabled: bool = True,
    mvp4_components: Mvp4Components,
    runtime: AgentRuntime,
    base_executor: StepExecutorPort,
    sdd: SddPort,
    human_approval_service: HumanApprovalService | None,
    clock: Clock,
    id_generator: IdGenerator,
    logger: GitHubOutboundLogger | None,
    metrics: Any,
    tracer: TechnicalTracer | None = None,
    environ: Mapping[str, str] | None = None,
) -> Mvp5Components:
    runtime_tracer = tracer if tracer is not None else NoOpTracer()
    _seed_github_allowlist(engine, mvp4_config.workspace.repositories, now=clock.now())
    signer = Rs256JwtSigner(app_id=config.github.app_id, private_key_pem=config.github.private_key_pem)
    rest_api = GitHubRestApi(
        config=GitHubRestConfig(
            api_base_url=config.github.api_base_url,
            timeout_seconds=config.github.timeout_seconds,
            max_attempts=config.github.max_attempts,
            base_backoff_seconds=config.github.base_backoff_seconds,
            max_backoff_seconds=config.github.max_backoff_seconds,
            jitter_ratio=config.github.jitter_ratio,
        ),
        app_jwt=signer,
        clock=clock,
        transport=config.github.transport,
        sleep=config.github.sleep,
        rng=config.github.rng,
        tracer=runtime_tracer,
        logger=logger,
    )
    token_provider = CachingGitHubTokenProvider(
        api=rest_api,
        clock=clock,
        refresh_margin_seconds=config.github.token_refresh_margin_seconds,
        tracer=runtime_tracer,
    )
    env = dict(os.environ if environ is None else environ)
    publisher = CliGitBranchPublisher(
        git_binary=config.github.push_git_binary,
        timeout_seconds=config.github.push_timeout_seconds,
        environ=env,
    )
    registry_adapter = SqlAlchemyGitHubRepositoryRegistryAdapter(engine)
    github_service = GitHubOutboundService(
        registry=registry_adapter,
        api=rest_api,
        token_provider=token_provider,
        pusher=publisher,
        uow_factory=SqlAlchemyPullRequestStoreUnitOfWorkFactory(engine),
        clock=clock,
        id_generator=id_generator,
        logger=logger,
        metrics=metrics,
        tracer=runtime_tracer,
    )
    repositories = {item.repository_id: item for item in mvp4_config.workspace.repositories}
    step_executor = Mvp5StepExecutor(
        base_executor=base_executor,
        runtime=runtime,
        sdd=sdd,
        workspace_service=mvp4_components.workspace_service,
        quality_service=mvp4_components.quality_service,
        github_service=github_service,
        human_approval_service=human_approval_service,
        repositories=repositories,
        pr_gate_enabled=pr_gate_enabled,
        logger=logger,
        tracer=runtime_tracer,
    )
    return Mvp5Components(
        github_service=github_service,
        rest_api=rest_api,
        token_provider=token_provider,
        publisher=publisher,
        step_executor=step_executor,
    )


__all__ = [
    "GitHubRuntimeConfig",
    "Mvp5Components",
    "Mvp5Config",
    "Mvp5StepExecutor",
    "build_github_runtime_config_from_env",
    "build_mvp5_components",
]
