from __future__ import annotations

import random
from uuid import uuid4

import pytest

from specflow.workflow.adapters.step_executor import DeterministicStepExecutor
from specflow.workflow.application.contracts import (
    StepExecutionRequest,
    StepExecutorOutcome,
)
from specflow.workflow.application.step_service import (
    StepRetryPolicy,
    WorkflowStepServiceConfig,
)


def test_step_retry_policy_is_bounded_and_deterministic() -> None:
    policy = StepRetryPolicy(base_seconds=2.0, cap_seconds=10.0, jitter_ratio=0.25)
    first = policy.delay_seconds(1, random.Random(7))
    assert first == policy.delay_seconds(1, random.Random(7))
    assert 1.5 <= first <= 2.5
    second = policy.delay_seconds(2, random.Random(7))
    assert 3.0 <= second <= 5.0
    capped = policy.delay_seconds(8, random.Random(3))
    assert 7.5 <= capped <= 12.5
    assert policy.delay_seconds(0, random.Random(1)) >= 0.0
    with pytest.raises(ValueError):
        StepRetryPolicy(base_seconds=0.0)
    with pytest.raises(ValueError):
        StepRetryPolicy(jitter_ratio=1.5)
    with pytest.raises(ValueError):
        WorkflowStepServiceConfig(lease_ttl_seconds=0)
    with pytest.raises(ValueError):
        WorkflowStepServiceConfig(heartbeat_interval_seconds=0)


def test_deterministic_step_executor_returns_stable_reference() -> None:
    request = StepExecutionRequest(
        workflow_run_id=uuid4(),
        step_id=uuid4(),
        step_name="implement",
        attempt=2,
        lease_epoch=3,
        correlation_id="corr-1",
        scope_id=uuid4(),
    )
    executor = DeterministicStepExecutor()
    first = executor.execute(request)
    second = executor.execute(request)
    assert first == second
    assert first.outcome is StepExecutorOutcome.SUCCEEDED
    assert first.executor_ref == "deterministic:implement:attempt-2"
