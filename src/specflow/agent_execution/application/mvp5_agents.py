from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import ValidationError

from ..domain.value_objects import AgentArtifactType, AgentName, AgentStatus
from .cognitive_agents import build_untrusted_user_message, redact_sensitive_text
from .contracts import (
    AgentArtifactRef,
    AgentContext,
    AgentInvocationMetadata,
    AgentPullRequest,
    AgentResult,
    AgentReviewFinding,
    AgentReviewReport,
)
from .execution_contracts import (
    PullRequestProposalOutput,
    ReviewReportOutput,
)
from .llm_contracts import (
    LlmGenerationConfig,
    LlmInvocationMetadata,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmRole,
)
from .ports import AgentPort, LlmGateway
from .prompts import PromptDefinition


def _invocation_metadata(prompt: PromptDefinition, response: LlmResponse) -> AgentInvocationMetadata:
    return AgentInvocationMetadata(
        provider=response.provider,
        model=response.model,
        prompt_version=prompt.prompt_version,
        input_tokens=response.usage.prompt_tokens,
        output_tokens=response.usage.completion_tokens,
        total_tokens=response.usage.total_tokens,
        estimated_cost_usd=response.usage.estimated_cost_usd,
        latency_ms=response.latency_ms,
        attempts=response.attempts,
        request_id=response.request_id,
    )


def _llm_request(
    context: AgentContext,
    prompt: PromptDefinition,
    *,
    generation: LlmGenerationConfig,
    schema: dict[str, Any],
) -> LlmRequest:
    metadata = LlmInvocationMetadata(
        workflow_run_id=context.workflow_run_id,
        step_id=context.step_id,
        step_name=context.step_name,
        attempt=context.attempt,
        agent_name=context.agent_name,
        prompt_version=prompt.prompt_version,
        invocation_id=context.invocation_id,
        correlation_id=context.correlation_id,
        issue_number=context.issue_number,
    )
    return LlmRequest(
        metadata=metadata,
        messages=(
            LlmMessage(role=LlmRole.SYSTEM, content=prompt.system_prompt),
            LlmMessage(role=LlmRole.USER, content=build_untrusted_user_message(context, prompt)),
        ),
        response_schema=schema,
        schema_name=prompt.output_schema_name,
        temperature=generation.temperature,
        max_output_tokens=generation.max_output_tokens,
    )


def _failed(
    agent_name: AgentName,
    summary: str,
    error_code: str,
    invocation: AgentInvocationMetadata | None = None,
) -> AgentResult:
    return AgentResult(
        agent_name=agent_name,
        status=AgentStatus.FAILED,
        summary=summary[:2000],
        error_code=error_code[:100],
        invocation=invocation,
    )


def _known_evidence_tokens(context: AgentContext) -> set[str]:
    tokens: set[str] = set()
    for item in context.evidence:
        tokens.update(
            {
                item.external_id,
                item.external_version,
                item.content_hash,
                item.commit_sha,
            }
        )
    return tokens


def _has_passing_test_evidence(context: AgentContext, head_sha: str) -> bool:
    return any(
        item.kind == "TEST" and item.outcome == "PASS" and item.commit_sha.lower() == head_sha.lower()
        for item in context.evidence
    )


class ReviewAgent(AgentPort):
    """Agent Review réel : lecture seule, validation du SHA revu et des preuves de tests."""

    def __init__(
        self,
        *,
        gateway: LlmGateway,
        prompt: PromptDefinition,
        generation: LlmGenerationConfig | None = None,
    ) -> None:
        if prompt.agent_name is not AgentName.REVIEW:
            raise ValueError("review agent requires the review prompt")
        self._gateway = gateway
        self._prompt = prompt
        self._generation = generation if generation is not None else LlmGenerationConfig()

    def invoke(self, context: AgentContext) -> AgentResult:
        if context.agent_name is not AgentName.REVIEW:
            raise ValueError("ReviewAgent received a context for another agent")
        workspace = context.workspace
        head_sha = workspace.head_commit_sha if workspace is not None else None
        if workspace is None or head_sha is None:
            return _failed(AgentName.REVIEW, "workspace or head commit is missing", "WORKSPACE_CONTEXT_MISSING")
        response = self._gateway.complete(
            _llm_request(
                context,
                self._prompt,
                generation=self._generation,
                schema=ReviewReportOutput.model_json_schema(),
            )
        )
        invocation = _invocation_metadata(self._prompt, response)
        if response.structured_output is None:
            return _failed(
                AgentName.REVIEW,
                "LLM response did not contain a structured review report",
                "LLM_OUTPUT_INVALID",
                invocation,
            )
        try:
            output = ReviewReportOutput.model_validate(response.structured_output)
        except ValidationError:
            return _failed(
                AgentName.REVIEW,
                "LLM review report violates the review agent contract",
                "LLM_OUTPUT_INVALID",
                invocation,
            )
        if output.reviewed_commit_sha.lower() != head_sha.lower():
            return _failed(
                AgentName.REVIEW,
                "review report does not reference the exact workspace head commit",
                "REVIEWED_COMMIT_MISMATCH",
                invocation,
            )
        known = _known_evidence_tokens(context)
        unknown_refs = [ref for ref in output.evidence_refs if ref not in known]
        if unknown_refs:
            return _failed(
                AgentName.REVIEW,
                "review report cites unknown or inconsistent evidence",
                "REVIEW_EVIDENCE_MISMATCH",
                invocation,
            )
        if output.status == "APPROVED":
            if not _has_passing_test_evidence(context, head_sha):
                return _failed(
                    AgentName.REVIEW,
                    "APPROVED requires passing test evidence on the exact head commit",
                    "REVIEW_EVIDENCE_MISMATCH",
                    invocation,
                )
        elif output.status == "BLOCKED":
            return _failed(AgentName.REVIEW, output.summary, "REVIEW_BLOCKED", invocation)
        elif output.status == "ERROR":
            return _failed(AgentName.REVIEW, output.summary, "REVIEW_ERROR", invocation)
        else:
            if not any(item.blocking or item.severity == "BLOCKER" for item in output.findings):
                return _failed(
                    AgentName.REVIEW,
                    "CHANGES_REQUESTED review requires a blocking finding",
                    "REVIEW_FINDING_MISSING",
                    invocation,
                )
        findings = tuple(
            AgentReviewFinding(
                file=item.file_path,
                line=item.line_start,
                severity=item.severity,
                category=item.category,
                message=item.description,
                blocking=item.blocking,
                file_path=item.file_path,
                line_start=item.line_start,
                line_end=item.line_end,
                description=item.description,
                recommendation=item.recommendation,
                evidence=tuple(item.evidence_refs),
            )
            for item in output.findings
        )
        conclusion: Literal["PASS", "CHANGES_REQUESTED"] = (
            "PASS" if output.status == "APPROVED" else "CHANGES_REQUESTED"
        )
        report = AgentReviewReport(
            conclusion=conclusion,
            summary=output.summary[:1000],
            findings=findings,
            status=output.status,
            reviewed_commit_sha=output.reviewed_commit_sha.lower(),
            evidence_refs=tuple(output.evidence_refs),
        )
        return AgentResult(
            agent_name=AgentName.REVIEW,
            status=AgentStatus.OK,
            summary=output.summary[:2000],
            review_report=report,
            feedback=output.summary if output.status == "CHANGES_REQUESTED" else None,
            confidence=output.confidence,
            invocation=invocation,
        )


class PullRequestAgent(AgentPort):
    """Agent PR réel : prépare une proposition liée aux artefacts, tâches et preuves, sans GitHub."""

    _REQUIRED_ARTIFACTS = (
        AgentArtifactType.PRD,
        AgentArtifactType.FUNCTIONAL_SPECIFICATION,
        AgentArtifactType.ARCHITECTURE_DOCUMENT,
        AgentArtifactType.TECHNICAL_SPECIFICATION,
        AgentArtifactType.IMPLEMENTATION_PLAN,
    )

    def __init__(
        self,
        *,
        gateway: LlmGateway,
        prompt: PromptDefinition,
        generation: LlmGenerationConfig | None = None,
    ) -> None:
        if prompt.agent_name is not AgentName.PR:
            raise ValueError("PR agent requires the pull_request prompt")
        self._gateway = gateway
        self._prompt = prompt
        self._generation = generation if generation is not None else LlmGenerationConfig()

    def invoke(self, context: AgentContext) -> AgentResult:
        if context.agent_name is not AgentName.PR:
            raise ValueError("PullRequestAgent received a context for another agent")
        workspace = context.workspace
        head_sha = workspace.head_commit_sha if workspace is not None else None
        if workspace is None or head_sha is None:
            return _failed(AgentName.PR, "workspace or head commit is missing", "WORKSPACE_CONTEXT_MISSING")
        available = {item.artifact_type for item in context.artifacts if item.content is not None}
        if any(artifact_type not in available for artifact_type in self._REQUIRED_ARTIFACTS):
            return _failed(AgentName.PR, "required SDD artifacts are missing", "MISSING_CONTEXT_ARTIFACT")
        tasks = [
            item
            for item in context.artifacts
            if item.artifact_type is AgentArtifactType.TASK and item.content is not None
        ]
        if not tasks:
            return _failed(AgentName.PR, "required TASK artifacts are missing", "MISSING_CONTEXT_ARTIFACT")
        try:
            response = self._gateway.complete(
                _llm_request(
                    context,
                    self._prompt,
                    generation=self._generation,
                    schema=PullRequestProposalOutput.model_json_schema(),
                )
            )
        except Exception as exc:
            return _failed(AgentName.PR, f"LLM invocation failed: {type(exc).__name__}", "LLM_INVOCATION_FAILED")
        invocation = _invocation_metadata(self._prompt, response)
        if response.structured_output is None:
            return _failed(
                AgentName.PR,
                "LLM response did not contain a structured PR proposal",
                "LLM_OUTPUT_INVALID",
                invocation,
            )
        try:
            output = PullRequestProposalOutput.model_validate(response.structured_output)
        except ValidationError:
            return _failed(
                AgentName.PR,
                "LLM PR proposal violates the PR agent contract",
                "LLM_OUTPUT_INVALID",
                invocation,
            )
        if output.commit_sha.lower() != head_sha.lower():
            return _failed(
                AgentName.PR,
                "PR proposal commit does not match workspace head",
                "PR_COMMIT_MISMATCH",
                invocation,
            )
        if output.head_branch != workspace.branch_name:
            return _failed(AgentName.PR, "PR source branch mismatch", "PR_BRANCH_MISMATCH", invocation)
        if output.base_branch != workspace.base_branch:
            return _failed(AgentName.PR, "PR base branch mismatch", "PR_BASE_BRANCH_MISMATCH", invocation)
        known_artifacts = {str(item.artifact_id) for item in context.artifacts if item.content is not None}
        known_tasks = {str(item.artifact_id) for item in tasks}
        known_tests = {
            token for item in context.evidence if item.kind == "TEST" for token in (item.external_id, item.content_hash)
        }
        known_evidence = {
            token
            for item in context.evidence
            if item.kind == "EVIDENCE"
            for token in (item.external_id, item.content_hash)
        }
        if not set(output.artifact_references) <= known_artifacts:
            return _failed(AgentName.PR, "PR proposal cites a fabricated artifact", "PR_REFERENCE_INVALID", invocation)
        if not set(output.task_references) <= known_tasks:
            return _failed(AgentName.PR, "PR proposal cites a fabricated task", "PR_REFERENCE_INVALID", invocation)
        if not set(output.test_references) <= known_tests:
            return _failed(AgentName.PR, "PR proposal cites a fabricated test", "PR_REFERENCE_INVALID", invocation)
        if not set(output.evidence_references) <= known_evidence:
            return _failed(AgentName.PR, "PR proposal cites fabricated evidence", "PR_REFERENCE_INVALID", invocation)
        if redact_sensitive_text(output.title) != output.title or redact_sensitive_text(output.body) != output.body:
            return _failed(
                AgentName.PR,
                "PR proposal contains sensitive secret-like content",
                "PR_PROPOSAL_SENSITIVE_DATA",
                invocation,
            )
        artifacts_by_id = {str(item.artifact_id): item for item in context.artifacts if item.content is not None}
        citations: list[AgentArtifactRef] = []
        seen: set[str] = set()
        for ref in output.artifact_references:
            if ref in seen:
                continue
            seen.add(ref)
            artifact = artifacts_by_id[ref]
            citations.append(
                AgentArtifactRef(
                    artifact_id=artifact.artifact_id,
                    version=artifact.version,
                    content_hash=artifact.content_hash,
                    schema_version=artifact.schema_version,
                )
            )
        proposal = AgentPullRequest(
            title=output.title,
            body=output.body,
            head_branch=output.head_branch,
            base_branch=output.base_branch,
            commit_sha=output.commit_sha.lower(),
            summary=output.summary,
            issue_reference=output.issue_reference,
            artifact_references=tuple(output.artifact_references),
            task_references=tuple(output.task_references),
            test_references=tuple(output.test_references),
            evidence_references=tuple(output.evidence_references),
            architecture_decisions=tuple(output.architecture_decisions),
        )
        return AgentResult(
            agent_name=AgentName.PR,
            status=AgentStatus.OK,
            summary=output.summary[:2000],
            pull_request=proposal,
            citations=tuple(citations),
            confidence=output.confidence,
            invocation=invocation,
        )


def build_mvp5_agents(
    *,
    gateway: LlmGateway,
    prompts: Any,
    generation: LlmGenerationConfig | None = None,
) -> dict[AgentName, AgentPort]:
    """Construit les agents réels Review et PR (lecture seule, sans outils)."""
    return {
        AgentName.REVIEW: ReviewAgent(
            gateway=gateway,
            prompt=prompts.get(AgentName.REVIEW),
            generation=generation,
        ),
        AgentName.PR: PullRequestAgent(
            gateway=gateway,
            prompt=prompts.get(AgentName.PR),
            generation=generation,
        ),
    }


def parse_json_context_for_tests(payload: str) -> dict[str, Any]:
    """Helper de test : valide qu'un payload de contexte reste un objet JSON."""
    parsed = json.loads(payload)
    if not isinstance(parsed, dict):
        raise ValueError("context payload must be a JSON object")
    return parsed


__all__ = [
    "PullRequestAgent",
    "ReviewAgent",
    "build_mvp5_agents",
    "parse_json_context_for_tests",
]
