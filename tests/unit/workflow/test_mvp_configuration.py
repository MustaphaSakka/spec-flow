from __future__ import annotations

import pytest

from specflow.bootstrap.mvp import MvpScenarioConfig
from specflow.workflow.application.contracts import (
    StepExecutionResult,
    StepExecutorOutcome,
)
from specflow.workflow.application.orchestrator import WorkflowConfig


def test_workflow_config_defaults_and_validation() -> None:
    config = WorkflowConfig()
    assert config.pr_gate_enabled is True
    assert config.max_correction_iterations == 3
    assert config.profile_key == "minimal"
    assert WorkflowConfig(pr_gate_enabled=False, max_correction_iterations=1).max_correction_iterations == 1
    with pytest.raises(ValueError):
        WorkflowConfig(max_correction_iterations=0)
    with pytest.raises(ValueError):
        WorkflowConfig(max_correction_iterations=-1)


def test_mvp_scenario_config_defaults_and_validation() -> None:
    config = MvpScenarioConfig()
    assert config.profile_key == "mvp"
    assert config.profile_version == 1
    assert config.max_correction_iterations == 3
    assert config.pr_gate_enabled is True
    assert config.simulated_approvals_enabled is False
    with pytest.raises(ValueError):
        MvpScenarioConfig(max_correction_iterations=0)
    with pytest.raises(ValueError):
        MvpScenarioConfig(step_lease_ttl_seconds=0)
    with pytest.raises(ValueError):
        MvpScenarioConfig(inbox_max_attempts=0)


def test_step_execution_result_exposes_normalized_outcomes_without_transition_authority() -> None:
    assert {item.value for item in StepExecutorOutcome} == {
        "SUCCEEDED",
        "NEEDS_CORRECTION",
        "NEEDS_CLARIFICATION",
        "REFUSED",
        "TRANSIENT_ERROR",
        "PERMANENT_ERROR",
        "CANCELLED",
    }
    result = StepExecutionResult(
        outcome=StepExecutorOutcome.NEEDS_CORRECTION,
        error_code="TESTS_FAILED",
        feedback="simulated failure",
        details={"test": "failed"},
    )
    assert result.artifacts == ()
    assert result.external_references == ()
    assert result.feedback == "simulated failure"
    with pytest.raises(TypeError):
        StepExecutionResult(  # type: ignore[call-arg]
            outcome=StepExecutorOutcome.SUCCEEDED,
            next_state="COMPLETED",
        )
