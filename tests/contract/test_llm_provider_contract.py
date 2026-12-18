from __future__ import annotations

import os
from uuid import uuid4

import pytest

from specflow.agent_execution.application.llm_contracts import (
    LlmInvocationMetadata,
    LlmMessage,
    LlmRequest,
    LlmRole,
)
from specflow.agent_execution.domain.value_objects import AgentName
from specflow.bootstrap.llm import LlmSettings, build_llm_gateway


@pytest.mark.skipif(
    os.environ.get("SPECFLOW_LLM_CONTRACT_TEST") != "1",
    reason="opt-in real LLM provider contract test (set SPECFLOW_LLM_CONTRACT_TEST=1 and SPECFLOW_LLM_* env)",
)
def test_real_openai_compatible_provider_structured_contract_opt_in() -> None:
    settings = LlmSettings(mode="openai_compatible")
    gateway = build_llm_gateway(settings)
    request = LlmRequest(
        metadata=LlmInvocationMetadata(
            workflow_run_id=uuid4(),
            step_id=uuid4(),
            step_name="contract",
            attempt=1,
            agent_name=AgentName.PRODUCT,
            prompt_version="contract@v1",
            invocation_id="contract-test",
            correlation_id="contract-test",
            issue_number=1,
        ),
        messages=(
            LlmMessage(
                role=LlmRole.SYSTEM,
                content=(
                    "You are a contract test. Reply only with a JSON object containing the boolean "
                    "field ok set to true."
                ),
            ),
            LlmMessage(role=LlmRole.USER, content="Confirm the structured output contract."),
        ),
        response_schema={
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        },
        schema_name="contract_output",
    )
    response = gateway.complete(request)
    assert response.structured_output is not None
    assert response.structured_output.get("ok") is True
    assert response.provider == settings.provider_name
    assert response.model
    assert response.latency_ms >= 0
