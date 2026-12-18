from __future__ import annotations

import json
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

from ..application.contracts import (
    AgentArtifactProposal,
    AgentArtifactRef,
    AgentContext,
    AgentExternalReferenceProposal,
    AgentPullRequest,
    AgentResult,
    AgentReviewFinding,
    AgentReviewReport,
    AgentTestResult,
)
from ..application.ports import AgentPort
from ..domain.value_objects import (
    AgentArtifactType,
    AgentExternalReferenceKind,
    AgentName,
    AgentStatus,
)


@dataclass(frozen=True, slots=True)
class SimulatedAgentBehavior:
    """Scénario déterministe de simulation pour les tests et la CI (aucun LLM)."""

    testing_failures: int = 0
    review_changes_requested: int = 0
    product_validation_failures: int = 0

    def __post_init__(self) -> None:
        if self.testing_failures < 0 or self.review_changes_requested < 0 or self.product_validation_failures < 0:
            raise ValueError("simulated failure counts must be non-negative")


def _digest(payload: Any) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return "sha256:" + sha256(encoded).hexdigest()


def _latest_ref(
    context: AgentContext,
    artifact_type: AgentArtifactType,
    *,
    statuses: frozenset[str] = frozenset({"VALIDATED", "APPROVED"}),
) -> AgentArtifactRef | None:
    candidates = [
        item
        for item in context.artifacts
        if item.artifact_type is artifact_type and item.freshness == "FRESH" and item.status in statuses
    ]
    if not candidates:
        return None
    latest = max(candidates, key=lambda item: (item.version, str(item.artifact_id)))
    return AgentArtifactRef(
        artifact_id=latest.artifact_id,
        version=latest.version,
        content_hash=latest.content_hash,
        schema_version=latest.schema_version,
    )


def _upstream(context: AgentContext, *artifact_types: AgentArtifactType) -> tuple[AgentArtifactRef, ...]:
    refs = [ref for artifact_type in artifact_types if (ref := _latest_ref(context, artifact_type)) is not None]
    return tuple(refs)


class ProductAgent:
    def __init__(self, behavior: SimulatedAgentBehavior | None = None) -> None:
        self._behavior = behavior or SimulatedAgentBehavior()

    def invoke(self, context: AgentContext) -> AgentResult:
        invalid = context.attempt <= self._behavior.product_validation_failures
        problem = (
            f"Issue #{context.issue_number} requires a deterministic change "
            f"in repository {context.repository_id} (attempt {context.attempt})."
        )
        content = {
            "problem": problem,
            "goals": [] if invalid else ["Deliver the requested change through the SpecFlow MVP pipeline"],
            "nonGoals": ["Autonomous agent behaviour", "Automatic pull request merge"],
            "actors": ["Developer"],
            "useCases": [f"Implement issue #{context.issue_number}"],
            "constraints": ["Respect repository conventions and human approval gates"],
            "assumptions": ["The repository is accessible in a later workspace increment"],
            "openQuestions": [],
            "scopeReference": f"github:{context.repository_id}:issue:{context.issue_number}",
        }
        return AgentResult(
            agent_name=AgentName.PRODUCT,
            status=AgentStatus.OK,
            summary=f"Simulated PRD for issue #{context.issue_number}",
            artifacts=(AgentArtifactProposal(artifact_type=AgentArtifactType.PRD, content=content),),
        )


class SpecificationAgent:
    def invoke(self, context: AgentContext) -> AgentResult:
        statement = (
            f"The system shall implement the change requested by issue "
            f"#{context.issue_number} (attempt {context.attempt})."
        )
        content = {
            "requirements": [
                {
                    "id": "REQ-001",
                    "statement": statement,
                    "acceptanceCriteria": [
                        {
                            "id": "AC-001-1",
                            "given": "a valid workflow request for the issue",
                            "when": "the deterministic pipeline executes",
                            "then": "the requested capability is delivered and verified",
                        }
                    ],
                }
            ],
            "edgeCases": ["Empty or ambiguous input is escalated by the orchestrator", f"Attempt {context.attempt}"],
            "outOfScope": ["Real LLM provider integration in MVP-1"],
            "questions": [],
            "sources": [f"github:{context.repository_id}:issue:{context.issue_number}"],
        }
        return AgentResult(
            agent_name=AgentName.SPECIFICATION,
            status=AgentStatus.OK,
            summary="Simulated functional specification",
            artifacts=(
                AgentArtifactProposal(
                    artifact_type=AgentArtifactType.FUNCTIONAL_SPECIFICATION,
                    content=content,
                    upstream_refs=_upstream(context, AgentArtifactType.PRD),
                ),
            ),
            citations=_upstream(context, AgentArtifactType.PRD),
        )


class ArchitectureAgent:
    def invoke(self, context: AgentContext) -> AgentResult:
        functional = _upstream(context, AgentArtifactType.FUNCTIONAL_SPECIFICATION)
        architecture_content = {
            "context": f"SpecFlow modular monolith with hexagonal bounded contexts (attempt {context.attempt})",
            "decisions": [
                {
                    "id": "DECISION-001",
                    "title": "Keep orchestration deterministic and sequential",
                    "context": "MVP-1 validates orchestration without autonomous agents",
                    "decision": "Use the existing workflow orchestrator with simulated agents",
                    "alternatives": ["Introduce an external agent framework"],
                    "consequences": "Sequential execution with explicit orchestrator-owned transitions",
                }
            ],
            "componentImpacts": ["workflow", "agent_execution"],
            "risks": ["Scope creep beyond the MVP pipeline"],
            "references": [str(ref.artifact_id) for ref in functional],
        }
        design_overview = (
            "Agents return structured candidates; the orchestrator records them "
            f"through existing services (attempt {context.attempt})."
        )
        technical_content = {
            "designOverview": design_overview,
            "interfaces": [
                {"name": "StepExecutorPort", "description": "Normalized execution result to the orchestrator"}
            ],
            "dataModel": "Existing M2 artifacts and external references, no new M2 artifact types",
            "constraints": ["No direct agent access to workflow persistence"],
            "testStrategy": "Deterministic unit and PostgreSQL integration tests",
            "securityConsiderations": "Bounded context, untrusted external content, no secrets in outputs",
            "knownRisks": ["Simulated agents do not prove real LLM quality"],
            "references": [str(ref.artifact_id) for ref in functional],
        }
        return AgentResult(
            agent_name=AgentName.ARCHITECTURE,
            status=AgentStatus.OK,
            summary="Simulated architecture document and technical specification",
            artifacts=(
                AgentArtifactProposal(
                    artifact_type=AgentArtifactType.ARCHITECTURE_DOCUMENT,
                    content=architecture_content,
                    upstream_refs=functional,
                ),
                AgentArtifactProposal(
                    artifact_type=AgentArtifactType.TECHNICAL_SPECIFICATION,
                    content=technical_content,
                    upstream_refs=functional,
                ),
            ),
            citations=functional,
        )


class PlanningAgent:
    def invoke(self, context: AgentContext) -> AgentResult:
        functional = _upstream(context, AgentArtifactType.FUNCTIONAL_SPECIFICATION)
        plan_summary = (
            f"Deterministic implementation plan for issue #{context.issue_number} (attempt {context.attempt})"
        )
        plan_content = {
            "summary": plan_summary,
            "steps": ["Create domain model", "Implement orchestration", "Add tests"],
            "ordering": ["TASK-001", "TASK-002"],
            "verificationStrategy": "Run pytest, ruff, mypy and import-linter",
            "risks": ["Incomplete simulated output"],
            "rollback": "Revert the dedicated branch before merge",
            "requirementCoverage": [{"requirement": "REQ-001", "tasks": ["TASK-001", "TASK-002"]}],
            "references": [str(ref.artifact_id) for ref in functional],
        }
        task_one = {
            "taskKey": "TASK-001",
            "title": "Implement MVP orchestration step",
            "description": f"Implement the deterministic orchestration change (attempt {context.attempt})",
            "kind": "feature",
            "dependsOn": [],
            "verificationCriteria": ["Unit tests pass"],
            "expectedTouches": ["src/widget.py"],
            "requirementRefs": ["REQ-001"],
        }
        task_two = {
            "taskKey": "TASK-002",
            "title": "Verify MVP orchestration change",
            "description": f"Add and run verification tests (attempt {context.attempt})",
            "kind": "test",
            "dependsOn": ["TASK-001"],
            "verificationCriteria": ["Pytest suite passes"],
            "expectedTouches": ["tests/widget_test.py"],
            "requirementRefs": ["REQ-001"],
        }
        return AgentResult(
            agent_name=AgentName.PLANNING,
            status=AgentStatus.OK,
            summary="Simulated implementation plan and tasks",
            artifacts=(
                AgentArtifactProposal(
                    artifact_type=AgentArtifactType.IMPLEMENTATION_PLAN,
                    content=plan_content,
                ),
                AgentArtifactProposal(
                    artifact_type=AgentArtifactType.TASK,
                    content=task_one,
                ),
                AgentArtifactProposal(
                    artifact_type=AgentArtifactType.TASK,
                    content=task_two,
                ),
            ),
            citations=functional,
        )


class CodingAgent:
    def invoke(self, context: AgentContext) -> AgentResult:
        branch = f"specflow/{context.workflow_run_id}"
        commit_sha = sha256(f"{context.workflow_run_id}:{context.step_name}:{context.attempt}".encode()).hexdigest()[
            :40
        ]
        payload = {
            "branch": branch,
            "commit_sha": commit_sha,
            "attempt": context.attempt,
            "workflow_run_id": str(context.workflow_run_id),
        }
        reference = AgentExternalReferenceProposal(
            kind=AgentExternalReferenceKind.CODE_CHANGE,
            external_id=f"branch:{branch}",
            external_version=commit_sha,
            content_hash=_digest(payload),
            source_context="simulated_workspace",
        )
        return AgentResult(
            agent_name=AgentName.CODING,
            status=AgentStatus.OK,
            summary=f"Simulated code change commit {commit_sha[:12]} on {branch}",
            external_references=(reference,),
        )


class TestingAgent:
    def __init__(self, behavior: SimulatedAgentBehavior | None = None) -> None:
        self._behavior = behavior or SimulatedAgentBehavior()

    def invoke(self, context: AgentContext) -> AgentResult:
        failed = context.attempt <= self._behavior.testing_failures
        test_id = f"test-run:{context.workflow_run_id}:attempt-{context.attempt}"
        evidence_id = f"evidence:{context.workflow_run_id}:attempt-{context.attempt}"
        test_payload = {
            "command": "pytest -q",
            "passed": not failed,
            "attempt": context.attempt,
            "workflow_run_id": str(context.workflow_run_id),
        }
        evidence_payload = {"test_id": test_id, "summary": "Simulated test evidence", **test_payload}
        references = (
            AgentExternalReferenceProposal(
                kind=AgentExternalReferenceKind.TEST,
                external_id=test_id,
                external_version=f"attempt-{context.attempt}",
                content_hash=_digest(test_payload),
                source_context="simulated_sandbox",
            ),
            AgentExternalReferenceProposal(
                kind=AgentExternalReferenceKind.EVIDENCE,
                external_id=evidence_id,
                external_version=f"attempt-{context.attempt}",
                content_hash=_digest(evidence_payload),
                source_context="simulated_sandbox",
            ),
        )
        summary = "Simulated tests failed" if failed else "Simulated tests passed"
        return AgentResult(
            agent_name=AgentName.TESTING,
            status=AgentStatus.OK,
            summary=summary,
            external_references=references,
            test_result=AgentTestResult(
                passed=not failed,
                total=2,
                failed=1 if failed else 0,
                commands=("pytest -q",),
                summary=summary,
            ),
            feedback=summary if failed else None,
        )


class ReviewAgent:
    def __init__(self, behavior: SimulatedAgentBehavior | None = None) -> None:
        self._behavior = behavior or SimulatedAgentBehavior()

    def invoke(self, context: AgentContext) -> AgentResult:
        changes_requested = context.attempt <= self._behavior.review_changes_requested
        if changes_requested:
            report = AgentReviewReport(
                conclusion="CHANGES_REQUESTED",
                summary="Simulated review requests changes",
                findings=(
                    AgentReviewFinding(
                        file="src/widget.py",
                        line=1,
                        severity="BLOCKER",
                        category="functional",
                        message="Simulated blocking finding requiring a correction",
                        blocking=True,
                    ),
                ),
            )
        else:
            report = AgentReviewReport(
                conclusion="PASS",
                summary="Simulated review passed without blocking finding",
                findings=(),
            )
        return AgentResult(
            agent_name=AgentName.REVIEW,
            status=AgentStatus.OK,
            summary=report.summary,
            review_report=report,
            feedback=report.summary if changes_requested else None,
        )


class PRAgent:
    def invoke(self, context: AgentContext) -> AgentResult:
        workspace = context.workspace
        if workspace is not None and workspace.head_commit_sha and len(workspace.head_commit_sha) >= 40:
            branch = workspace.branch_name
            commit_sha = workspace.head_commit_sha[:40]
        else:
            branch = f"specflow/{context.workflow_run_id}"
            commit_sha = sha256(
                f"{context.workflow_run_id}:{context.step_name}:{context.attempt}".encode()
            ).hexdigest()[:40]
        body = (
            f"## SpecFlow simulated Pull Request\n\n"
            f"- Workflow: `{context.workflow_run_id}`\n"
            f"- Issue: #{context.issue_number}\n"
            f"- Correlation: `{context.correlation_id}`\n\n"
            "Generated by the deterministic MVP-1 PR agent simulation; no GitHub API was called."
        )
        pull_request = AgentPullRequest(
            title=f"SpecFlow change for issue #{context.issue_number}",
            body=body,
            head_branch=branch,
            base_branch="main",
            commit_sha=commit_sha,
            simulated_number=1,
            simulated_url=f"https://github.com/simulated/repo-{context.repository_id}/pull/1",
        )
        return AgentResult(
            agent_name=AgentName.PR,
            status=AgentStatus.OK,
            summary="Simulated Pull Request prepared",
            pull_request=pull_request,
        )


def default_simulated_agents(
    behavior: SimulatedAgentBehavior | None = None,
) -> dict[AgentName, AgentPort]:
    active_behavior = behavior or SimulatedAgentBehavior()
    return {
        AgentName.PRODUCT: ProductAgent(active_behavior),
        AgentName.SPECIFICATION: SpecificationAgent(),
        AgentName.ARCHITECTURE: ArchitectureAgent(),
        AgentName.PLANNING: PlanningAgent(),
        AgentName.CODING: CodingAgent(),
        AgentName.TESTING: TestingAgent(active_behavior),
        AgentName.REVIEW: ReviewAgent(active_behavior),
        AgentName.PR: PRAgent(),
    }


class SimulatedAgentRegistry:
    def __init__(self, agents: dict[AgentName, AgentPort] | None = None) -> None:
        self._agents = agents if agents is not None else default_simulated_agents()

    def get(self, agent_name: AgentName) -> AgentPort:
        agent = self._agents.get(agent_name)
        if agent is None:
            raise KeyError(f"unknown simulated agent: {agent_name.value}")
        return agent
