from __future__ import annotations

import json
import re
import time
from hashlib import sha256
from typing import Any
from uuid import UUID

from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.value_objects import (
    QualityReviewError,
    SandboxExecutionPolicy,
    SandboxRunStatus,
    TestCommandDefinition,
    TestOutcome,
)
from .contracts import (
    ReviewReportView,
    SandboxExecutionRequest,
    SandboxExecutionResult,
    TestCommandDescriptor,
    TestRunResult,
)
from .ports import (
    NoOpQualityMetrics,
    NullQualityLogger,
    QualityReviewLogger,
    QualityReviewMetrics,
    QualityReviewServiceConfig,
    QualityReviewUnitOfWorkFactory,
    SandboxPort,
    WorkspaceExecutionPort,
)

_PASSED_RE = re.compile(r"(\d+)\s+passed\b", re.IGNORECASE)
_FAILED_RE = re.compile(r"(\d+)\s+failed\b", re.IGNORECASE)
_SKIPPED_RE = re.compile(r"(\d+)\s+skipped\b", re.IGNORECASE)
_REDACTIONS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\b(?:sk|rk)-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-]{8,}"),
    re.compile(
        r"(?i)\b[A-Za-z0-9_.-]*(?:api[_-]?key|access[_-]?token|secret|password|authorization)\s*[:=]\s*['\"]?[^\s'\",}]+"
    ),
)


def _redact_and_truncate(value: str, limit: int) -> str:
    text = value
    for pattern in _REDACTIONS:
        text = pattern.sub("[REDACTED]", text)
    if len(text) > limit:
        suffix = "\n...[truncated]"
        return text[: max(0, limit - len(suffix))] + suffix
    return text


def _canonical_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    return "sha256:" + sha256(encoded).hexdigest()


def _parse_count(pattern: re.Pattern[str], text: str) -> int | None:
    match = pattern.search(text)
    return int(match.group(1)) if match is not None else None


class QualityReviewService:
    """Exécution de tests via SandboxPort, classification PASS/FAIL/BLOCKED/ERROR et preuves liées au commit."""

    def __init__(
        self,
        *,
        uow_factory: QualityReviewUnitOfWorkFactory,
        sandbox: SandboxPort,
        workspace_port: WorkspaceExecutionPort,
        config: QualityReviewServiceConfig,
        clock: Clock,
        id_generator: IdGenerator,
        logger: QualityReviewLogger | None = None,
        metrics: QualityReviewMetrics | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._sandbox = sandbox
        self._workspaces = workspace_port
        self._config = config
        self._clock = clock
        self._ids = id_generator
        self._logger: QualityReviewLogger = logger if logger is not None else NullQualityLogger()
        self._metrics: QualityReviewMetrics = metrics if metrics is not None else NoOpQualityMetrics()
        self._tracer = tracer if tracer is not None else NoOpTracer()

    @property
    def policy(self) -> SandboxExecutionPolicy:
        return self._config.policy

    def available_commands(self, *, role: str = "testing") -> tuple[TestCommandDescriptor, ...]:
        return tuple(
            TestCommandDescriptor(
                command_id=command.command_id,
                description=command.description or f"{command.command_id} ({command.program})",
                allowed_roles=tuple(sorted(command.allowed_roles)),
                timeout_seconds=command.timeout_seconds,
            )
            for command in self._config.policy.commands_for_role(role)
        )

    def get_test_run(self, run_id: UUID) -> TestRunResult:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            result = uow.get_test_run_by_id(run_id)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        if result is None:
            raise QualityReviewError(f"test run {run_id} not found")
        return result

    def list_test_runs(self, workflow_run_id: UUID) -> list[TestRunResult]:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            runs = uow.list_test_runs(workflow_run_id)
            uow.commit()
            return runs
        except Exception:
            uow.rollback()
            raise

    def record_review_report(
        self,
        *,
        workflow_run_id: UUID,
        workflow_step_id: UUID,
        attempt: int,
        status: str,
        summary: str,
        reviewed_commit_sha: str,
        findings: list[dict[str, Any]],
        evidence_refs: list[str],
        proposal: dict[str, Any] | None = None,
        proposal_hash: str | None = None,
        invocation: dict[str, Any] | None = None,
    ) -> ReviewReportView:
        if attempt < 1:
            raise QualityReviewError("review attempt must be positive")
        if status not in ("APPROVED", "CHANGES_REQUESTED", "BLOCKED", "ERROR"):
            raise QualityReviewError("invalid review status")
        if not summary.strip() or len(summary) > 4000:
            raise QualityReviewError("review summary must be non-empty and bounded")
        if re.fullmatch(r"[0-9a-f]{40}([0-9a-f]{24})?", reviewed_commit_sha) is None:
            raise QualityReviewError("reviewed_commit_sha must be a lowercase git SHA")
        if proposal is not None:
            if proposal_hash is None or re.fullmatch(r"sha256:[0-9a-f]{64}", proposal_hash) is None:
                raise QualityReviewError("proposal_hash is required for a review proposal")
        elif proposal_hash is not None:
            raise QualityReviewError("proposal_hash requires a review proposal")
        if status == "APPROVED" and proposal is None:
            raise QualityReviewError("APPROVED review requires a persisted PR proposal")
        now = self._clock.now()
        uow = self._uow_factory.create()
        uow.begin()
        try:
            existing = uow.get_review_report(workflow_run_id, workflow_step_id, attempt)
            if existing is not None:
                uow.commit()
                return existing
            report = ReviewReportView(
                id=self._ids.new_uuid(),
                workflow_run_id=workflow_run_id,
                workflow_step_id=workflow_step_id,
                attempt=attempt,
                status=status,  # type: ignore[arg-type]
                summary=summary,
                reviewed_commit_sha=reviewed_commit_sha,
                findings=tuple(findings),
                evidence_refs=tuple(evidence_refs),
                proposal=proposal,
                proposal_hash=proposal_hash,
                invocation=invocation,
                created_at=now,
            )
            uow.insert_review_report(report)
            stored = uow.get_review_report(workflow_run_id, workflow_step_id, attempt) or report
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        self._metrics.increment("review_reports_total")
        self._logger.info(
            "review_report_recorded",
            workflow_run_id=str(workflow_run_id),
            workflow_step_id=str(workflow_step_id),
            attempt=attempt,
            status=status,
            reviewed_commit_sha=reviewed_commit_sha,
            proposal_hash=proposal_hash,
        )
        return stored

    def list_review_reports(self, workflow_run_id: UUID) -> list[ReviewReportView]:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            reports = uow.list_review_reports(workflow_run_id)
            uow.commit()
            return reports
        except Exception:
            uow.rollback()
            raise

    def find_latest_approved_review_report(
        self, workflow_run_id: UUID, *, commit_sha: str | None = None
    ) -> ReviewReportView | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            report = uow.find_latest_approved_review_report(workflow_run_id, commit_sha)
            uow.commit()
            return report
        except Exception:
            uow.rollback()
            raise

    def run_test_command(
        self,
        *,
        workflow_run_id: UUID,
        workspace_id: UUID,
        command_id: str,
        idempotency_key: str,
        role: str = "testing",
    ) -> TestRunResult:
        command = self._config.policy.command_for(command_id, role=role)
        if not idempotency_key.strip():
            raise QualityReviewError("idempotency_key is required")
        existing = self._find_existing(idempotency_key)
        if existing is not None:
            return existing
        target = self._workspaces.get_execution_target(workspace_id)
        if target is None:
            raise QualityReviewError("workspace execution target not found")
        if target.workflow_run_id != workflow_run_id:
            raise QualityReviewError("workspace does not belong to workflow")
        started = time.perf_counter()
        now = self._clock.now()
        execution_id = self._ids.new_uuid()
        sandbox_result: SandboxExecutionResult | None = None
        blocked_error: str | None = None
        if not target.clean:
            blocked_error = "WORKSPACE_NOT_CLEAN"
        else:
            request = SandboxExecutionRequest(
                execution_id=execution_id,
                workflow_run_id=workflow_run_id,
                workspace_id=workspace_id,
                workspace_host_path=target.workspace_host_path,
                workspace_read_only=command.read_only_workspace,
                commit_sha=target.head_commit_sha,
                command_id=command.command_id,
                program=command.program,
                args=command.args,
                working_directory=command.working_directory,
                timeout_seconds=command.timeout_seconds,
                environment=command.environment,
                network_enabled=self._config.policy.network_enabled,
            )
            with self._tracer.start_span(
                "testing.run",
                span_attributes(
                    workflow_run_id=str(workflow_run_id),
                    workspace_id=str(workspace_id),
                    commit_sha=target.head_commit_sha,
                    command_id=command.command_id,
                    agent_role=role,
                ),
            ) as run_span:
                try:
                    sandbox_result = self._sandbox.execute(request)
                except Exception as exc:
                    sandbox_result = SandboxExecutionResult(
                        execution_id=execution_id,
                        status=SandboxRunStatus.ERROR,
                        error_code="SANDBOX_UNAVAILABLE",
                    )
                    self._logger.error(
                        "sandbox_execution_error",
                        workflow_run_id=str(workflow_run_id),
                        command_id=command.command_id,
                        error_type=type(exc).__name__,
                    )
                run_span.set_attribute("sandbox_status", sandbox_result.status.value)
                if sandbox_result.exit_code is not None:
                    run_span.set_attribute("exit_code", sandbox_result.exit_code)
        outcome, error_code = self._classify(command, sandbox_result, blocked_error=blocked_error)
        duration_ms = (
            sandbox_result.duration_ms if sandbox_result is not None else int((time.perf_counter() - started) * 1000)
        )
        stdout = _redact_and_truncate(
            sandbox_result.stdout if sandbox_result is not None else "", self._config.max_excerpt_chars
        )
        stderr = _redact_and_truncate(
            sandbox_result.stderr if sandbox_result is not None else "", self._config.max_excerpt_chars
        )
        combined = f"{stdout}\n{stderr}"
        tests_passed = _parse_count(_PASSED_RE, combined)
        tests_failed = _parse_count(_FAILED_RE, combined)
        tests_skipped = _parse_count(_SKIPPED_RE, combined)
        counts = [item for item in (tests_passed, tests_failed, tests_skipped) if item is not None]
        tests_total = sum(counts) if counts else None
        exit_code = sandbox_result.exit_code if sandbox_result is not None else None
        sandbox_status = sandbox_result.status.value if sandbox_result is not None else SandboxRunStatus.BLOCKED.value
        summary = self._summary(command.command_id, outcome, exit_code, counts, error_code)
        bundle: dict[str, Any] = {
            "workflow_run_id": str(workflow_run_id),
            "workspace_id": str(workspace_id),
            "commit_sha": target.head_commit_sha,
            "branch_name": target.branch_name,
            "command_id": command.command_id,
            "command": list(command.command_display),
            "working_directory": command.working_directory,
            "policy_version": self._config.policy.policy_version,
            "sandbox_status": sandbox_status,
            "outcome": outcome.value,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "tests_total": tests_total,
            "tests_passed": tests_passed,
            "tests_failed": tests_failed,
            "tests_skipped": tests_skipped,
            "stdout_excerpt": stdout,
            "stderr_excerpt": stderr,
            "error_code": error_code,
            "executed_at": now.isoformat(),
        }
        evidence_hash = _canonical_hash(bundle)
        run_id = self._ids.new_uuid()
        evidence_id = self._ids.new_uuid()
        test_content_hash = _canonical_hash(
            {
                "run_id": str(run_id),
                "commit_sha": target.head_commit_sha,
                "command_id": command.command_id,
                "outcome": outcome.value,
                "exit_code": exit_code,
                "tests_passed": tests_passed,
                "tests_failed": tests_failed,
                "tests_skipped": tests_skipped,
                "evidence_hash": evidence_hash,
            }
        )
        result = TestRunResult(
            run_id=run_id,
            workflow_run_id=workflow_run_id,
            workspace_id=workspace_id,
            commit_sha=target.head_commit_sha,
            command_id=command.command_id,
            outcome=outcome,
            exit_code=exit_code,
            duration_ms=duration_ms,
            tests_total=tests_total,
            tests_passed=tests_passed,
            tests_failed=tests_failed,
            tests_skipped=tests_skipped,
            summary=summary,
            stdout_excerpt=stdout,
            stderr_excerpt=stderr,
            error_code=error_code,
            evidence_bundle_id=evidence_id,
            test_external_id=f"test-run:{run_id}",
            test_content_hash=test_content_hash,
            evidence_external_id=f"evidence:{evidence_id}",
            evidence_content_hash=evidence_hash,
            created_at=now,
            created=True,
        )
        uow = self._uow_factory.create()
        uow.begin()
        try:
            replay = uow.get_test_run_by_idempotency(idempotency_key)
            if replay is not None:
                uow.commit()
                return replay
            uow.save_test_run(
                result,
                idempotency_key=idempotency_key,
                policy_version=self._config.policy.policy_version,
                bundle=bundle,
            )
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        with self._tracer.start_span(
            "testing.result",
            span_attributes(
                workflow_run_id=str(workflow_run_id),
                workspace_id=str(workspace_id),
                commit_sha=target.head_commit_sha,
                command_id=command.command_id,
                outcome=outcome.value,
                exit_code=exit_code,
                tests_passed=tests_passed,
                tests_failed=tests_failed,
                evidence_hash=evidence_hash,
            ),
        ) as result_span:
            result_span.set_attribute("run_id", str(run_id))
        self._metrics.increment("testing_runs_total")
        self._metrics.increment(f"testing_outcome:{outcome.value}")
        self._logger.info(
            "test_run_recorded",
            workflow_run_id=str(workflow_run_id),
            workspace_id=str(workspace_id),
            commit_sha=target.head_commit_sha,
            command_id=command.command_id,
            outcome=outcome.value,
            exit_code=exit_code,
            tests_passed=tests_passed,
            tests_failed=tests_failed,
            duration_ms=duration_ms,
            evidence_external_id=result.evidence_external_id,
        )
        return result

    def _find_existing(self, idempotency_key: str) -> TestRunResult | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            result = uow.get_test_run_by_idempotency(idempotency_key)
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    @staticmethod
    def _classify(
        command: TestCommandDefinition,
        sandbox_result: SandboxExecutionResult | None,
        *,
        blocked_error: str | None,
    ) -> tuple[TestOutcome, str | None]:
        if blocked_error is not None:
            return TestOutcome.BLOCKED, blocked_error
        if sandbox_result is None:
            return TestOutcome.ERROR, "SANDBOX_RESULT_MISSING"
        if sandbox_result.status is SandboxRunStatus.ERROR:
            return TestOutcome.ERROR, sandbox_result.error_code or "SANDBOX_ERROR"
        if sandbox_result.status in (
            SandboxRunStatus.TIMED_OUT,
            SandboxRunStatus.RESOURCE_LIMITED,
            SandboxRunStatus.BLOCKED,
        ):
            return TestOutcome.BLOCKED, sandbox_result.error_code or f"SANDBOX_{sandbox_result.status.value}"
        if sandbox_result.exit_code is None:
            return TestOutcome.ERROR, "SANDBOX_NO_EXIT_CODE"
        combined = f"{sandbox_result.stdout}\n{sandbox_result.stderr}".casefold()
        if any(marker.casefold() in combined for marker in command.environment_error_markers):
            return TestOutcome.BLOCKED, "ENVIRONMENT_ERROR"
        if sandbox_result.exit_code in (126, 127):
            return TestOutcome.BLOCKED, "COMMAND_NOT_FOUND"
        if sandbox_result.exit_code == 0:
            if command.success_markers and not any(marker.casefold() in combined for marker in command.success_markers):
                return TestOutcome.BLOCKED, "SUCCESS_MARKER_MISSING"
            return TestOutcome.PASS, None
        return TestOutcome.FAIL, "TESTS_FAILED"

    @staticmethod
    def _summary(
        command_id: str,
        outcome: TestOutcome,
        exit_code: int | None,
        counts: list[int],
        error_code: str | None,
    ) -> str:
        details = f"command={command_id} outcome={outcome.value} exit_code={exit_code}"
        if len(counts) == 3:
            details += f" passed={counts[0]} failed={counts[1]} skipped={counts[2]}"
        if error_code:
            details += f" error_code={error_code}"
        return details
