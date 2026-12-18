from __future__ import annotations

import json
from typing import Any

from ..application.llm_contracts import LlmRequest, LlmResponse, LlmUsage
from ..application.llm_errors import LlmStructuredOutputError
from ..application.ports import LlmGateway
from ..domain.value_objects import AgentName

DETERMINISTIC_PROVIDER = "deterministic-fake"
DETERMINISTIC_MODEL = "deterministic-fake"


def deterministic_structured_output(request: LlmRequest) -> dict[str, Any]:
    """Sortie déterministe valide pour le mode CI (jamais utilisée comme preuve d'un fournisseur réel)."""
    metadata = request.metadata
    attempt = metadata.attempt
    workflow_id = str(metadata.workflow_run_id)
    issue_number = metadata.issue_number or 0
    agent = metadata.agent_name
    if agent is AgentName.PRODUCT:
        return {
            "status": "OK",
            "summary": f"Deterministic simulated PRD for issue #{issue_number}",
            "questions": [],
            "confidence": "HIGH",
            "prd": {
                "problem": (
                    f"Issue #{issue_number} requires a deterministic change in the SpecFlow pipeline "
                    f"(attempt {attempt})."
                ),
                "goals": ["Deliver the requested change through the SpecFlow MVP pipeline"],
                "nonGoals": ["Autonomous agent behaviour", "Automatic pull request merge"],
                "actors": ["Developer"],
                "useCases": [f"Implement issue #{issue_number}"],
                "constraints": ["Respect repository conventions and human approval gates"],
                "assumptions": ["The provider output is deterministic in CI mode"],
                "openQuestions": [],
                "scopeReference": f"workflow:{workflow_id}:issue:{issue_number}:attempt:{attempt}",
            },
        }
    if agent is AgentName.SPECIFICATION:
        return {
            "status": "OK",
            "summary": f"Deterministic simulated functional specification (attempt {attempt})",
            "questions": [],
            "confidence": "HIGH",
            "functionalSpecification": {
                "requirements": [
                    {
                        "id": "REQ-001",
                        "statement": (
                            "The system SHALL implement the change requested by the issue through "
                            f"the sequential SpecFlow pipeline (attempt {attempt})."
                        ),
                        "acceptanceCriteria": [
                            {
                                "id": "AC-001",
                                "given": "a validated PRD and a workflow scope",
                                "when": "the functional specification is validated and approved",
                                "then": "the workflow can proceed to architecture",
                            }
                        ],
                    }
                ],
                "edgeCases": ["An ambiguous issue is escalated by the orchestrator"],
                "outOfScope": ["Real LLM provider integration in deterministic CI mode"],
                "questions": [],
                "sources": [f"workflow:{workflow_id}:attempt:{attempt}"],
            },
        }
    if agent is AgentName.ARCHITECTURE:
        references = [f"workflow:{workflow_id}:attempt:{attempt}"]
        return {
            "status": "OK",
            "summary": f"Deterministic simulated architecture and technical specification (attempt {attempt})",
            "questions": [],
            "confidence": "HIGH",
            "architectureDocument": {
                "context": (
                    "SpecFlow modular monolith with hexagonal bounded contexts and deterministic orchestration "
                    f"(attempt {attempt})."
                ),
                "decisions": [
                    {
                        "id": "DECISION-001",
                        "title": "Keep orchestration deterministic and sequential",
                        "context": "The pipeline executes one specialized agent at a time.",
                        "decision": "Use the existing workflow orchestrator with explicit agent ports.",
                        "alternatives": ["Introduce an external agent framework"],
                        "consequences": "Sequential execution with explicit orchestrator-owned transitions.",
                    }
                ],
                "componentImpacts": ["workflow", "agent_execution"],
                "risks": ["Provider output quality is not evaluated by the deterministic fake"],
                "references": references,
            },
            "technicalSpecification": {
                "designOverview": (
                    "Cognitive agents call LlmGateway behind a port; the orchestrator records outputs through M2 "
                    f"(attempt {attempt})."
                ),
                "interfaces": [
                    {
                        "name": "LlmGateway",
                        "description": "Port applicatif d'invocation LLM avec erreurs normalisées",
                    }
                ],
                "dataModel": "Existing M2 artefacts and external references; no new M2 artefact type.",
                "constraints": ["No direct agent access to workflow persistence or database"],
                "testStrategy": "Deterministic unit, architecture and PostgreSQL integration tests",
                "securityConsiderations": "Untrusted context delimited, no secrets, no tool execution",
                "knownRisks": ["Deterministic fake does not prove real model quality"],
                "references": references,
            },
        }
    if agent is AgentName.PLANNING:
        references = [f"workflow:{workflow_id}:attempt:{attempt}"]
        return {
            "status": "OK",
            "summary": f"Deterministic simulated implementation plan (attempt {attempt})",
            "questions": [],
            "confidence": "HIGH",
            "implementationPlan": {
                "summary": (
                    f"Deterministic implementation plan for issue #{issue_number} (attempt {attempt})"
                ),
                "steps": ["Implement the domain change", "Add verification tests"],
                "ordering": ["TASK-001", "TASK-002"],
                "verificationStrategy": "Run pytest, ruff, mypy and import-linter",
                "risks": ["Incomplete simulated output"],
                "rollback": "Revert the dedicated branch before merge",
                "requirementCoverage": [
                    {"requirement": "REQ-001", "tasks": ["TASK-001", "TASK-002"]}
                ],
                "references": references,
            },
            "tasks": [
                {
                    "taskKey": "TASK-001",
                    "title": "Implement pipeline change",
                    "description": f"Implement the deterministic pipeline change (attempt {attempt})",
                    "kind": "feature",
                    "dependsOn": [],
                    "verificationCriteria": ["Unit tests pass"],
                    "expectedTouches": ["src/widget.py"],
                    "requirementRefs": ["REQ-001"],
                },
                {
                    "taskKey": "TASK-002",
                    "title": "Verify pipeline change",
                    "description": f"Add and run verification tests (attempt {attempt})",
                    "kind": "test",
                    "dependsOn": ["TASK-001"],
                    "verificationCriteria": ["Integration tests pass"],
                    "expectedTouches": ["tests/test_widget.py"],
                    "requirementRefs": ["REQ-001"],
                },
            ],
        }
    raise LlmStructuredOutputError(f"no deterministic structured output for agent {agent.value}")


class DeterministicLlmGateway(LlmGateway):
    """Gateway déterministe de CI : aucun réseau, aucun secret, réponses structurées valides."""

    def __init__(
        self,
        *,
        provider: str = DETERMINISTIC_PROVIDER,
        model: str = DETERMINISTIC_MODEL,
    ) -> None:
        self._provider = provider
        self._model = model

    @property
    def provider(self) -> str:
        return self._provider

    @property
    def model(self) -> str:
        return self._model

    def complete(self, request: LlmRequest) -> LlmResponse:
        if request.response_schema is None:
            text = json.dumps({"summary": "deterministic response"}, ensure_ascii=False)
            return LlmResponse(
                text=text,
                structured_output=None,
                provider=self.provider,
                model=self.model,
                usage=LlmUsage(
                    prompt_tokens=max(1, sum(len(message.content) for message in request.messages) // 4),
                    completion_tokens=max(1, len(text) // 4),
                    total_tokens=max(1, sum(len(message.content) for message in request.messages) // 4)
                    + max(1, len(text) // 4),
                ),
                finish_reason="stop",
                request_id=f"deterministic:{request.metadata.invocation_id}",
                latency_ms=0.0,
                attempts=1,
            )
        structured = deterministic_structured_output(request)
        text = json.dumps(structured, ensure_ascii=False, sort_keys=True)
        prompt_tokens = max(1, sum(len(message.content) for message in request.messages) // 4)
        completion_tokens = max(1, len(text) // 4)
        return LlmResponse(
            text=text,
            structured_output=structured,
            provider=self.provider,
            model=self.model,
            usage=LlmUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
            ),
            finish_reason="stop",
            request_id=f"deterministic:{request.metadata.invocation_id}",
            latency_ms=0.0,
            attempts=1,
        )
