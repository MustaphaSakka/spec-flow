from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.errors import (
    GitHubBranchError,
    GitHubOutboundError,
    GitHubPullRequestAlreadyExistsError,
    GitHubRepositoryNotAllowedError,
    GitHubTransientError,
    GitHubValidationError,
)
from ..domain.model import RegisteredRepository
from ..domain.outbound import (
    PullRequestEventRecord,
    PullRequestRecord,
    RemotePullRequest,
)
from .outbound import (
    EnsurePullRequestCommand,
    GitBranchPushPort,
    GitHubApiPort,
    GitHubOutboundLogger,
    GitHubOutboundMetrics,
    GitHubPullRequestResult,
    GitHubRepositoryRegistryPort,
    GitHubTokenProviderPort,
    NoOpGitHubOutboundMetrics,
    NullGitHubOutboundLogger,
    PullRequestStoreUnitOfWorkFactory,
)


def _body_hash(body: str) -> str:
    return "sha256:" + sha256(body.encode("utf-8")).hexdigest()


class GitHubOutboundService:
    """Service applicatif GitHub sortant : allowlist, branche contrôlée et PR idempotente."""

    def __init__(
        self,
        *,
        registry: GitHubRepositoryRegistryPort,
        api: GitHubApiPort,
        token_provider: GitHubTokenProviderPort,
        pusher: GitBranchPushPort,
        uow_factory: PullRequestStoreUnitOfWorkFactory,
        clock: Clock,
        id_generator: IdGenerator,
        logger: GitHubOutboundLogger | None = None,
        metrics: GitHubOutboundMetrics | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._registry = registry
        self._api = api
        self._tokens = token_provider
        self._pusher = pusher
        self._uow_factory = uow_factory
        self._clock = clock
        self._ids = id_generator
        self._logger: GitHubOutboundLogger = logger if logger is not None else NullGitHubOutboundLogger()
        self._metrics: GitHubOutboundMetrics = metrics if metrics is not None else NoOpGitHubOutboundMetrics()
        self._tracer = tracer if tracer is not None else NoOpTracer()

    def ensure_pull_request(self, command: EnsurePullRequestCommand) -> GitHubPullRequestResult:
        with self._tracer.start_span(
            "github.pr.ensure",
            span_attributes(
                workflow_run_id=str(command.workflow_run_id),
                repository_id=command.repository_id,
                source_branch=command.source_branch,
                base_branch=command.base_branch,
                commit_sha=command.commit_sha,
                proposal_hash=command.proposal_hash,
            ),
        ) as span:
            repository = self._allowed_repository(command)
            expected_branch = f"specflow/{command.workflow_run_id}"
            if command.source_branch != expected_branch:
                raise GitHubValidationError(
                    "source branch must equal specflow/<workflow-run-id>",
                    error_code="GITHUB_SOURCE_BRANCH_INVALID",
                )
            if command.base_branch != repository.default_branch:
                raise GitHubValidationError(
                    "base branch is not the registered repository base branch",
                    error_code="GITHUB_BASE_BRANCH_MISMATCH",
                )
            if not repository.pr_enabled:
                raise GitHubRepositoryNotAllowedError(
                    "pull requests are disabled for this repository",
                    error_code="GITHUB_PR_DISABLED",
                )
            existing = self._find_existing(command, repository)
            if existing is not None and existing.state == "OPEN" and existing.github_pr_number is not None:
                span.set_attribute("outcome", "existing_local")
                span.set_attribute("pr_number", existing.github_pr_number)
                return GitHubPullRequestResult(record=existing, created=False, reconciled=True, branch_pushed=False)
            if existing is not None:
                self._validate_existing_binding(existing, command, repository)
            token = self._tokens.get_token(repository.installation_id.value, repository.full_name)
            base_sha = self._verify_branch(
                repository.full_name,
                command.base_branch,
                token,
                missing_error_code="GITHUB_BASE_BRANCH_NOT_FOUND",
            )
            if base_sha is None:  # pragma: no cover - helper raises on None
                raise GitHubBranchError("base branch not found", error_code="GITHUB_BASE_BRANCH_NOT_FOUND")
            branch_pushed = self._ensure_source_branch(
                command,
                repository,
                token,
                span=span,
            )
            record = self._ensure_pending_record(existing, command, repository)
            try:
                remote = self._api.find_open_pull_request(
                    repository.full_name,
                    command.source_branch,
                    command.base_branch,
                    token,
                )
            except GitHubOutboundError as exc:
                self._record_failure(record, exc.error_code)
                raise
            if remote is not None:
                reconciled = self._reconcile_remote(record, remote, command, branch_pushed)
                span.set_attribute("outcome", "reconciled")
                span.set_attribute("pr_number", reconciled.record.github_pr_number or 0)
                self._metrics.increment("github_pr_reconciled_total")
                return reconciled
            try:
                created_remote = self._api.create_pull_request(
                    repository.full_name,
                    command.source_branch,
                    command.base_branch,
                    command.title,
                    command.body,
                    token,
                )
            except GitHubPullRequestAlreadyExistsError:
                try:
                    remote_existing = self._api.find_open_pull_request(
                        repository.full_name,
                        command.source_branch,
                        command.base_branch,
                        token,
                    )
                except GitHubOutboundError as exc:
                    self._record_failure(record, exc.error_code)
                    raise
                if remote_existing is None:
                    error = GitHubTransientError(
                        "GitHub reported an existing pull request that could not be reconciled",
                        error_code="GITHUB_PR_RECONCILE_PENDING",
                    )
                    self._record_failure(record, error.error_code)
                    raise error
                reconciled = self._reconcile_remote(record, remote_existing, command, branch_pushed)
                span.set_attribute("outcome", "reconciled_after_conflict")
                span.set_attribute("pr_number", reconciled.record.github_pr_number or 0)
                self._metrics.increment("github_pr_reconciled_total")
                return reconciled
            except GitHubOutboundError as exc:
                self._record_failure(record, exc.error_code)
                raise
            opened = self._mark_open(record, created_remote, command, branch_pushed, event_type="pr_created")
            span.set_attribute("outcome", "created")
            span.set_attribute("pr_number", opened.record.github_pr_number or 0)
            self._metrics.increment("github_pr_created_total")
            return GitHubPullRequestResult(
                record=opened.record, created=True, reconciled=False, branch_pushed=opened.branch_pushed
            )

    def _allowed_repository(self, command: EnsurePullRequestCommand) -> RegisteredRepository:
        repository = self._registry.find_by_repository_id(command.repository_id)
        if repository is None or not repository.active:
            raise GitHubRepositoryNotAllowedError(
                "repository is not registered or inactive in the GitHub allowlist",
                error_code="GITHUB_REPOSITORY_NOT_ALLOWED",
            )
        return repository

    def _find_existing(
        self, command: EnsurePullRequestCommand, repository: RegisteredRepository
    ) -> PullRequestRecord | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            by_key = uow.get_by_idempotency_key(command.idempotency_key)
            natural = uow.get_by_natural_key(
                repository.full_name,
                command.source_branch,
                command.base_branch,
                command.commit_sha,
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        if by_key is not None:
            self._validate_existing_binding(by_key, command, repository)
            if natural is not None and natural.id != by_key.id:
                raise GitHubValidationError(
                    "another pull request record exists for this branch and commit",
                    error_code="GITHUB_PR_NATURAL_KEY_CONFLICT",
                )
            return by_key
        if natural is not None:
            if natural.idempotency_key != command.idempotency_key:
                raise GitHubValidationError(
                    "another idempotency key already owns this branch and commit",
                    error_code="GITHUB_PR_NATURAL_KEY_CONFLICT",
                )
            return natural
        return None

    def _validate_existing_binding(
        self,
        record: PullRequestRecord,
        command: EnsurePullRequestCommand,
        repository: RegisteredRepository,
    ) -> None:
        if (
            record.repository_full_name != repository.full_name
            or record.source_branch != command.source_branch
            or record.base_branch != command.base_branch
            or record.commit_sha != command.commit_sha
            or record.proposal_hash != command.proposal_hash
            or record.title != command.title
        ):
            raise GitHubValidationError(
                "idempotency key or natural key was reused with different pull request content",
                error_code="GITHUB_PR_IDEMPOTENCY_CONFLICT",
            )

    def _verify_branch(
        self,
        full_name: str,
        branch: str,
        token: Any,
        *,
        missing_error_code: str,
    ) -> str | None:
        with self._tracer.start_span(
            "github.branch.verify",
            span_attributes(repository_full_name=full_name, branch=branch),
        ):
            head = self._api.get_branch_head(full_name, branch, token)
        if head is None:
            raise GitHubBranchError(
                f"branch {branch!r} was not found on GitHub",
                error_code=missing_error_code,
            )
        return head

    def _ensure_source_branch(
        self,
        command: EnsurePullRequestCommand,
        repository: RegisteredRepository,
        token: Any,
        *,
        span: Any,
    ) -> bool:
        with self._tracer.start_span(
            "github.branch.verify",
            span_attributes(
                repository_full_name=repository.full_name,
                branch=command.source_branch,
                commit_sha=command.commit_sha,
            ),
        ):
            remote_head = self._api.get_branch_head(repository.full_name, command.source_branch, token)
        if remote_head == command.commit_sha:
            return False
        if remote_head is not None:
            raise GitHubBranchError(
                "remote branch already exists at a different commit; force push is forbidden",
                error_code="GITHUB_REMOTE_BRANCH_DIVERGED",
            )
        remote_url = repository.push_remote_url or f"https://github.com/{repository.full_name}.git"
        with self._tracer.start_span(
            "github.branch.push",
            span_attributes(
                repository_full_name=repository.full_name,
                branch=command.source_branch,
                commit_sha=command.commit_sha,
                workflow_run_id=str(command.workflow_run_id),
            ),
        ):
            try:
                self._pusher.push(
                    workspace_path=command.workspace_path,
                    remote_url=remote_url,
                    branch=command.source_branch,
                    commit_sha=command.commit_sha,
                    token=token,
                )
            except GitHubOutboundError:
                raise
            except Exception as exc:
                raise GitHubBranchError(
                    f"controlled branch push failed: {type(exc).__name__}",
                    error_code="GITHUB_PUSH_FAILED",
                ) from exc
        verify = self._api.get_branch_head(repository.full_name, command.source_branch, token)
        if verify != command.commit_sha:
            raise GitHubBranchError(
                "remote branch head does not match the approved commit after push",
                error_code="GITHUB_PUSH_VERIFICATION_FAILED",
            )
        span.set_attribute("branch_pushed", True)
        self._metrics.increment("github_branch_pushed_total")
        return True

    def _ensure_pending_record(
        self,
        existing: PullRequestRecord | None,
        command: EnsurePullRequestCommand,
        repository: RegisteredRepository,
    ) -> PullRequestRecord:
        now = self._clock.now()
        if existing is not None:
            updated = PullRequestRecord(
                id=existing.id,
                workflow_run_id=existing.workflow_run_id,
                workflow_step_id=existing.workflow_step_id,
                repository_id=existing.repository_id,
                repository_full_name=existing.repository_full_name,
                installation_id=existing.installation_id,
                source_branch=existing.source_branch,
                base_branch=existing.base_branch,
                commit_sha=existing.commit_sha,
                title=existing.title,
                body_hash=existing.body_hash,
                proposal_hash=existing.proposal_hash,
                state=existing.state,
                idempotency_key=existing.idempotency_key,
                github_pr_id=existing.github_pr_id,
                github_pr_number=existing.github_pr_number,
                github_url=existing.github_url,
                created_at=existing.created_at,
                updated_at=now,
                reconciled_at=existing.reconciled_at,
                attempts=existing.attempts + 1,
                last_error_code=None,
            )
            self._save(updated, event_type="pr_attempt", details={"attempt": updated.attempts})
            return updated
        record = PullRequestRecord(
            id=self._ids.new_uuid(),
            workflow_run_id=command.workflow_run_id,
            workflow_step_id=command.workflow_step_id,
            repository_id=repository.repository_id.value,
            repository_full_name=repository.full_name,
            installation_id=repository.installation_id.value,
            source_branch=command.source_branch,
            base_branch=command.base_branch,
            commit_sha=command.commit_sha,
            title=command.title,
            body_hash=_body_hash(command.body),
            proposal_hash=command.proposal_hash,
            state="PENDING",
            idempotency_key=command.idempotency_key,
            github_pr_id=None,
            github_pr_number=None,
            github_url=None,
            created_at=now,
            updated_at=now,
            reconciled_at=None,
            attempts=1,
            last_error_code=None,
        )
        uow = self._uow_factory.create()
        uow.begin()
        try:
            uow.insert(record)
            uow.append_event(
                PullRequestEventRecord(
                    id=self._ids.new_uuid(),
                    workflow_run_id=command.workflow_run_id,
                    pull_request_id=record.id,
                    event_type="pr_attempt",
                    details={
                        "attempt": 1,
                        "branch": command.source_branch,
                        "base_branch": command.base_branch,
                        "commit_sha": command.commit_sha,
                    },
                    occurred_at=now,
                )
            )
            uow.commit()
            return record
        except Exception:
            uow.rollback()
            raise

    def _record_failure(self, record: PullRequestRecord, error_code: str) -> None:
        now = self._clock.now()
        failed = PullRequestRecord(
            id=record.id,
            workflow_run_id=record.workflow_run_id,
            workflow_step_id=record.workflow_step_id,
            repository_id=record.repository_id,
            repository_full_name=record.repository_full_name,
            installation_id=record.installation_id,
            source_branch=record.source_branch,
            base_branch=record.base_branch,
            commit_sha=record.commit_sha,
            title=record.title,
            body_hash=record.body_hash,
            proposal_hash=record.proposal_hash,
            state=record.state,
            idempotency_key=record.idempotency_key,
            github_pr_id=record.github_pr_id,
            github_pr_number=record.github_pr_number,
            github_url=record.github_url,
            created_at=record.created_at,
            updated_at=now,
            reconciled_at=record.reconciled_at,
            attempts=record.attempts,
            last_error_code=error_code[:100],
        )
        self._save(failed, event_type="pr_attempt_failed", details={"error_code": error_code[:100]})

    def _reconcile_remote(
        self,
        record: PullRequestRecord,
        remote: RemotePullRequest,
        command: EnsurePullRequestCommand,
        branch_pushed: bool,
    ) -> GitHubPullRequestResult:
        self._verify_remote(remote, command)
        opened = self._mark_open(record, remote, command, branch_pushed, event_type="pr_reconciled")
        return GitHubPullRequestResult(
            record=opened.record, created=False, reconciled=True, branch_pushed=opened.branch_pushed
        )

    @dataclass(frozen=True, slots=True)
    class _OpenedResult:
        record: PullRequestRecord
        branch_pushed: bool

    def _mark_open(
        self,
        record: PullRequestRecord,
        remote: RemotePullRequest,
        command: EnsurePullRequestCommand,
        branch_pushed: bool,
        *,
        event_type: str,
    ) -> _OpenedResult:
        self._verify_remote(remote, command)
        now = self._clock.now()
        opened = PullRequestRecord(
            id=record.id,
            workflow_run_id=record.workflow_run_id,
            workflow_step_id=record.workflow_step_id,
            repository_id=record.repository_id,
            repository_full_name=record.repository_full_name,
            installation_id=record.installation_id,
            source_branch=record.source_branch,
            base_branch=record.base_branch,
            commit_sha=record.commit_sha,
            title=record.title,
            body_hash=record.body_hash,
            proposal_hash=record.proposal_hash,
            state="OPEN",
            idempotency_key=record.idempotency_key,
            github_pr_id=remote.github_pr_id,
            github_pr_number=remote.number,
            github_url=remote.html_url,
            created_at=record.created_at,
            updated_at=now,
            reconciled_at=now,
            attempts=record.attempts,
            last_error_code=None,
        )
        self._save(
            opened,
            event_type=event_type,
            details={
                "github_pr_number": remote.number,
                "github_pr_id": remote.github_pr_id,
                "branch": command.source_branch,
                "base_branch": command.base_branch,
                "commit_sha": command.commit_sha,
                "proposal_hash": command.proposal_hash,
                "branch_pushed": branch_pushed,
            },
        )
        self._logger.info(
            "github_pull_request_persisted",
            workflow_run_id=str(command.workflow_run_id),
            repository_full_name=record.repository_full_name,
            github_pr_number=remote.number,
            github_pr_id=remote.github_pr_id,
            branch=command.source_branch,
            commit_sha=command.commit_sha,
            outcome=event_type,
        )
        return GitHubOutboundService._OpenedResult(record=opened, branch_pushed=branch_pushed)

    @staticmethod
    def _verify_remote(remote: RemotePullRequest, command: EnsurePullRequestCommand) -> None:
        if remote.source_branch != command.source_branch or remote.base_branch != command.base_branch:
            raise GitHubBranchError(
                "remote pull request does not match the approved branches",
                error_code="GITHUB_PR_BRANCH_MISMATCH",
            )
        if remote.head_sha.lower() != command.commit_sha.lower():
            raise GitHubBranchError(
                "remote pull request head does not match the approved commit",
                error_code="GITHUB_PR_HEAD_MISMATCH",
            )

    def _save(
        self,
        record: PullRequestRecord,
        *,
        event_type: str,
        details: dict[str, Any],
    ) -> None:
        now = self._clock.now()
        uow = self._uow_factory.create()
        uow.begin()
        try:
            uow.update(record)
            uow.append_event(
                PullRequestEventRecord(
                    id=self._ids.new_uuid(),
                    workflow_run_id=record.workflow_run_id,
                    pull_request_id=record.id,
                    event_type=event_type,
                    details=details,
                    occurred_at=now,
                )
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise


__all__ = ["GitHubOutboundService"]
