from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from specflow.agent_execution.adapters.simulated import (
    SimulatedAgentBehavior,
    default_simulated_agents,
)
from specflow.agent_execution.application.contracts import (
    AgentContext,
    AgentInvocationError,
    AgentResult,
)
from specflow.agent_execution.application.runtime import AgentRuntime
from specflow.agent_execution.domain.value_objects import (
    ALLOWED_TOOLS_BY_AGENT,
    AgentArtifactType,
    AgentExternalReferenceKind,
    AgentName,
    InvocationKey,
)

STEP_BY_AGENT = {
    AgentName.PRODUCT: "analyze",
    AgentName.SPECIFICATION: "specify",
    AgentName.ARCHITECTURE: "architect",
    AgentName.PLANNING: "plan",
    AgentName.CODING: "implement",
    AgentName.TESTING: "test",
    AgentName.REVIEW: "review",
    AgentName.PR: "create_pr",
}


def _context(agent_name: AgentName, *, attempt: int = 1) -> AgentContext:
    return AgentContext(
        invocation_id=f"wf:step:attempt-{attempt}",
        workflow_run_id=uuid4(),
        step_id=uuid4(),
        step_name=STEP_BY_AGENT[agent_name],
        attempt=attempt,
        agent_name=agent_name,
        scope_id=uuid4(),
        correlation_id="corr-1",
        repository_id=123,
        issue_number=42,
    )


def test_roster_contains_exactly_the_eight_initial_agents() -> None:
    agents = default_simulated_agents()
    assert set(agents) == set(AgentName)
    assert len(agents) == 8
    assert ALLOWED_TOOLS_BY_AGENT[AgentName.PRODUCT] == frozenset({"artifact.read", "repo.read"})
    assert "repo.write" in ALLOWED_TOOLS_BY_AGENT[AgentName.CODING]
    assert "github.pr.create" in ALLOWED_TOOLS_BY_AGENT[AgentName.PR]
    assert "github.pr.create" not in ALLOWED_TOOLS_BY_AGENT[AgentName.REVIEW]


def test_each_simulated_agent_respects_its_output_contract() -> None:
    runtime = AgentRuntime(default_simulated_agents())
    results = {name: runtime.invoke(_context(name)) for name in AgentName}
    assert [item.artifact_type for item in results[AgentName.PRODUCT].artifacts] == [AgentArtifactType.PRD]
    assert [item.artifact_type for item in results[AgentName.SPECIFICATION].artifacts] == [
        AgentArtifactType.FUNCTIONAL_SPECIFICATION
    ]
    assert {item.artifact_type for item in results[AgentName.ARCHITECTURE].artifacts} == {
        AgentArtifactType.ARCHITECTURE_DOCUMENT,
        AgentArtifactType.TECHNICAL_SPECIFICATION,
    }
    planning_types = [item.artifact_type for item in results[AgentName.PLANNING].artifacts]
    assert planning_types.count(AgentArtifactType.IMPLEMENTATION_PLAN) == 1
    assert planning_types.count(AgentArtifactType.TASK) == 2
    assert results[AgentName.CODING].external_references[0].kind is AgentExternalReferenceKind.CODE_CHANGE
    testing = results[AgentName.TESTING]
    assert testing.test_result is not None and testing.test_result.passed is True
    assert {ref.kind for ref in testing.external_references} == {
        AgentExternalReferenceKind.TEST,
        AgentExternalReferenceKind.EVIDENCE,
    }
    assert results[AgentName.REVIEW].review_report is not None
    assert results[AgentName.REVIEW].review_report.conclusion == "PASS"
    assert results[AgentName.PR].pull_request is not None
    assert results[AgentName.PR].pull_request.simulated_number == 1


def test_simulated_invocation_is_deterministic_for_same_context() -> None:
    context = _context(AgentName.CODING)
    agents = default_simulated_agents()
    first = agents[AgentName.CODING].invoke(context)
    second = agents[AgentName.CODING].invoke(context)
    assert first == second
    key = InvocationKey(
        workflow_run_id=context.workflow_run_id,
        step_name=context.step_name,
        attempt=context.attempt,
    )
    assert key.as_string() == f"{context.workflow_run_id}:{context.step_name}:{context.attempt}"


def test_behavior_scripts_testing_review_and_product_failures() -> None:
    behavior = SimulatedAgentBehavior(
        testing_failures=1,
        review_changes_requested=2,
        product_validation_failures=1,
    )
    agents = default_simulated_agents(behavior)
    test_first = agents[AgentName.TESTING].invoke(_context(AgentName.TESTING, attempt=1))
    test_second = agents[AgentName.TESTING].invoke(_context(AgentName.TESTING, attempt=2))
    assert test_first.test_result is not None and test_first.test_result.passed is False
    assert test_second.test_result is not None and test_second.test_result.passed is True
    review_first = agents[AgentName.REVIEW].invoke(_context(AgentName.REVIEW, attempt=1))
    review_third = agents[AgentName.REVIEW].invoke(_context(AgentName.REVIEW, attempt=3))
    assert review_first.review_report is not None and review_first.review_report.conclusion == "CHANGES_REQUESTED"
    assert review_third.review_report is not None and review_third.review_report.conclusion == "PASS"
    invalid_product = agents[AgentName.PRODUCT].invoke(_context(AgentName.PRODUCT, attempt=1))
    valid_product = agents[AgentName.PRODUCT].invoke(_context(AgentName.PRODUCT, attempt=2))
    assert invalid_product.artifacts[0].content["goals"] == []
    assert valid_product.artifacts[0].content["goals"]


def test_contract_rejects_extra_fields_wrong_output_and_non_ok_side_effects() -> None:
    with pytest.raises(ValidationError):
        AgentResult.model_validate(
            {
                "agent_name": "product",
                "status": "OK",
                "summary": "injected",
                "decision": "APPROVED",
                "state": "COMPLETED",
            }
        )
    with pytest.raises(ValidationError):
        AgentResult.model_validate(
            {
                "agent_name": "review",
                "status": "OK",
                "summary": "wrong agent output",
                "artifacts": [{"artifact_type": "PRD", "content": {}}],
            }
        )
    with pytest.raises(ValidationError):
        AgentResult.model_validate(
            {
                "agent_name": "product",
                "status": "NEEDS_CLARIFICATION",
                "summary": "needs question",
                "questions": [],
            }
        )
    with pytest.raises(ValidationError):
        AgentResult.model_validate(
            {
                "agent_name": "product",
                "status": "REFUSED",
                "summary": "refused",
                "artifacts": [{"artifact_type": "PRD", "content": {"problem": "x"}}],
            }
        )


def test_runtime_rejects_wrong_agent_name_and_agent_exceptions() -> None:
    class _WrongAgent:
        def invoke(self, context: AgentContext) -> AgentResult:
            return AgentResult.model_validate(
                {
                    "agent_name": "review",
                    "status": "OK",
                    "summary": "mismatch",
                    "review_report": {"conclusion": "PASS", "summary": "ok"},
                }
            )

    runtime = AgentRuntime({AgentName.PRODUCT: _WrongAgent()})
    with pytest.raises(AgentInvocationError):
        runtime.invoke(_context(AgentName.PRODUCT))
    with pytest.raises(AgentInvocationError):
        AgentRuntime({}).invoke(_context(AgentName.PRODUCT))

    class _RaisingAgent:
        def invoke(self, context: AgentContext) -> AgentResult:
            raise RuntimeError("boom")

    with pytest.raises(AgentInvocationError):
        AgentRuntime({AgentName.PRODUCT: _RaisingAgent()}).invoke(_context(AgentName.PRODUCT))


def test_invocation_key_validation() -> None:
    with pytest.raises(ValueError):
        InvocationKey(workflow_run_id=uuid4(), step_name="", attempt=1)
    with pytest.raises(ValueError):
        InvocationKey(workflow_run_id=uuid4(), step_name="analyze", attempt=0)
    context = _context(AgentName.PRODUCT)
    assert context.schema_version == "1.0"
    assert context.feedback is None
    assert datetime(2026, 1, 1, tzinfo=UTC)


def test_agent_contracts_have_no_human_decision_or_workflow_transition_fields() -> None:
    forbidden_result_fields = {
        "decision",
        "approval",
        "approval_decision",
        "transition",
        "next_step",
        "next_state",
        "workflow_state",
    }
    forbidden_context_fields = {"state", "transition", "decision", "approval", "next_state", "next_step"}
    assert forbidden_result_fields.isdisjoint(AgentResult.model_fields)
    assert forbidden_context_fields.isdisjoint(AgentContext.model_fields)
    for field in forbidden_result_fields:
        with pytest.raises(ValidationError):
            AgentResult.model_validate(
                {
                    "agent_name": "product",
                    "status": "OK",
                    "summary": "attempted human decision",
                    field: "APPROVED",
                }
            )
