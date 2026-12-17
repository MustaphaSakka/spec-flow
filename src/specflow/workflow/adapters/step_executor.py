from __future__ import annotations

from ..application.contracts import (
    StepExecutionRequest,
    StepExecutionResult,
    StepExecutorOutcome,
)


class DeterministicStepExecutor:
    """Exécuteur d'étapes déterministe M3.1 (aucun agent, aucun LLM, aucun code généré)."""

    def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
        return StepExecutionResult(
            outcome=StepExecutorOutcome.SUCCEEDED,
            executor_ref=f"deterministic:{request.step_name}:attempt-{request.attempt}",
        )
