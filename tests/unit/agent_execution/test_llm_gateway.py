from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from observability_support import RecordingTracer
from specflow.agent_execution.adapters.llm_deterministic import DeterministicLlmGateway
from specflow.agent_execution.adapters.llm_openai_compatible import (
    OpenAICompatibleLlmAdapter,
    OpenAICompatibleLlmConfig,
)
from specflow.agent_execution.application.cognitive_contracts import (
    ArchitectureAgentOutput,
    PlanningAgentOutput,
    ProductAgentOutput,
    SpecificationAgentOutput,
)
from specflow.agent_execution.application.llm_contracts import (
    LlmGenerationConfig,
    LlmInvocationMetadata,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmRole,
    LlmUsage,
)
from specflow.agent_execution.application.llm_errors import (
    LlmAuthenticationError,
    LlmBudgetExceededError,
    LlmContextTooLargeError,
    LlmGatewayError,
    LlmInvalidResponseError,
    LlmNetworkError,
    LlmProviderError,
    LlmRateLimitError,
    LlmStructuredOutputError,
    LlmTimeoutError,
)
from specflow.agent_execution.application.llm_runtime import (
    LlmBudgetPolicy,
    LlmRetryPolicy,
    ResilientLlmGateway,
)
from specflow.agent_execution.application.ports import LlmGateway
from specflow.agent_execution.domain.value_objects import AgentName
from specflow.bootstrap.llm import LlmSettings, build_llm_gateway, llm_generation_config

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
    "additionalProperties": False,
}


def _metadata(agent: AgentName = AgentName.PRODUCT, *, attempt: int = 1) -> LlmInvocationMetadata:
    return LlmInvocationMetadata(
        workflow_run_id=uuid4(),
        step_id=uuid4(),
        step_name="analyze",
        attempt=attempt,
        agent_name=agent,
        prompt_version="product@v1",
        invocation_id="wf:analyze:1",
        correlation_id="corr-llm",
        issue_number=42,
    )


def _request(
    *,
    schema: dict[str, Any] | None = None,
    agent: AgentName = AgentName.PRODUCT,
    prompt_chars: int = 10,
    max_output_tokens: int = 512,
) -> LlmRequest:
    return LlmRequest(
        metadata=_metadata(agent),
        messages=(
            LlmMessage(role=LlmRole.SYSTEM, content="system instructions"),
            LlmMessage(role=LlmRole.USER, content="x" * prompt_chars),
        ),
        response_schema=schema,
        schema_name="product_output" if schema is not None else None,
        temperature=0.0,
        max_output_tokens=max_output_tokens,
    )


def _adapter(
    handler: Any,
    *,
    structured_mode: str = "json_schema",
    input_price: float | None = None,
    output_price: float | None = None,
) -> OpenAICompatibleLlmAdapter:
    config = OpenAICompatibleLlmConfig(
        base_url="https://llm.example.test/v1",
        model="deepseek-v4.1",
        api_key="super-secret-api-key",
        provider_name="opencode_go",
        structured_output_mode=structured_mode,  # type: ignore[arg-type]
        input_cost_per_million_tokens=input_price,
        output_cost_per_million_tokens=output_price,
    )
    return OpenAICompatibleLlmAdapter(
        config,
        timeout_seconds=10.0,
        transport=httpx.MockTransport(handler),
    )


def _success_response(
    content: str,
    *,
    finish_reason: str = "stop",
    usage: dict[str, int] | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {
        "id": "req_123",
        "model": "deepseek-v4.1",
        "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish_reason}],
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body, headers={"x-request-id": "req_123"})


def test_openai_compatible_structured_success_sends_schema_and_maps_metadata() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return _success_response(
            json.dumps({"summary": "ok"}),
            usage={"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
        )

    adapter = _adapter(handler, input_price=1.0, output_price=2.0)
    request = _request(schema=SCHEMA)
    response = adapter.complete(request)
    assert response.structured_output == {"summary": "ok"}
    assert response.text == '{"summary": "ok"}'
    assert response.provider == "opencode_go"
    assert response.model == "deepseek-v4.1"
    assert response.usage.prompt_tokens == 12
    assert response.usage.completion_tokens == 5
    assert response.usage.total_tokens == 17
    assert response.usage.estimated_cost_usd == pytest.approx((12 * 1.0 + 5 * 2.0) / 1_000_000)
    assert response.finish_reason == "stop"
    assert response.request_id == "req_123"
    assert response.latency_ms >= 0
    assert len(captured) == 1
    sent = captured[0]
    assert str(sent.url) == "https://llm.example.test/v1/chat/completions"
    assert sent.headers["Authorization"] == "Bearer super-secret-api-key"
    body = json.loads(sent.content)
    assert body["model"] == "deepseek-v4.1"
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    assert body["temperature"] == 0.0
    assert body["max_tokens"] == 512
    assert body["stream"] is False
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["name"] == "product_output"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["response_format"]["json_schema"]["schema"] == SCHEMA
    assert "super-secret-api-key" not in repr(adapter._config)  # noqa: SLF001 - vérification de non-fuite


def test_openai_compatible_text_response_and_json_object_mode() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        if body.get("response_format") is not None:
            return _success_response(json.dumps({"summary": "json ok"}))
        return _success_response("plain text answer")

    adapter = _adapter(handler, structured_mode="json_object")
    response = adapter.complete(_request(schema=None))
    assert response.structured_output is None
    assert response.text == "plain text answer"
    assert "response_format" not in captured[0]
    assert response.usage.total_tokens == 0

    response_json_object = adapter.complete(_request(schema=SCHEMA))
    assert response_json_object.structured_output == {"summary": "json ok"}
    assert captured[1]["response_format"] == {"type": "json_object"}


def test_openai_compatible_structured_invalid_output_raises_structured_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return _success_response("plain text answer")

    adapter = _adapter(handler, structured_mode="json_object")
    with pytest.raises(LlmStructuredOutputError):
        adapter.complete(_request(schema=SCHEMA))


@pytest.mark.parametrize(
    ("status", "body", "expected", "retryable"),
    [
        (401, {"error": {"message": "bad key"}}, LlmAuthenticationError, False),
        (403, {"error": {"message": "forbidden"}}, LlmAuthenticationError, False),
        (429, {"error": {"message": "rate limited"}}, LlmRateLimitError, True),
        (408, {"error": {"message": "timeout"}}, LlmTimeoutError, True),
        (400, {"error": {"code": "context_length_exceeded"}}, LlmContextTooLargeError, False),
        (400, {"error": {"message": "invalid field"}}, LlmProviderError, False),
        (500, {"error": {"message": "server boom"}}, LlmProviderError, True),
        (503, {"error": {"message": "unavailable"}}, LlmProviderError, True),
    ],
)
def test_openai_compatible_http_error_mapping(
    status: int, body: dict[str, Any], expected: type[LlmGatewayError], retryable: bool
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return httpx.Response(status, json=body)

    adapter = _adapter(handler)
    with pytest.raises(expected) as exc_info:
        adapter.complete(_request(schema=SCHEMA))
    assert exc_info.value.retryable is retryable
    assert exc_info.value.status_code == status
    assert "super-secret-api-key" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(200, content=b"not-json"), LlmInvalidResponseError),
        (httpx.Response(200, json={"choices": []}), LlmInvalidResponseError),
        (httpx.Response(200, json={"choices": [{"message": {"content": "  "}}]}), LlmInvalidResponseError),
        (
            _success_response('{"wrong": 1}'),
            LlmStructuredOutputError,
        ),
        (
            _success_response('{"summary": "ok"}', finish_reason="length"),
            LlmStructuredOutputError,
        ),
        (
            _success_response("not json"),
            LlmStructuredOutputError,
        ),
    ],
)
def test_openai_compatible_invalid_provider_responses(
    response: httpx.Response, expected: type[LlmGatewayError]
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        del request
        return response

    adapter = _adapter(handler)
    with pytest.raises(expected):
        adapter.complete(_request(schema=SCHEMA))


def test_openai_compatible_timeout_and_network_errors() -> None:
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=request)

    def network_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LlmTimeoutError) as timeout_exc:
        _adapter(timeout_handler).complete(_request(schema=SCHEMA))
    assert timeout_exc.value.retryable is True
    assert "super-secret-api-key" not in str(timeout_exc.value)

    with pytest.raises(LlmNetworkError) as network_exc:
        _adapter(network_handler).complete(_request(schema=SCHEMA))
    assert network_exc.value.retryable is True
    assert "super-secret-api-key" not in str(network_exc.value)


class _ScriptedGateway(LlmGateway):
    def __init__(self, outcomes: list[LlmResponse | LlmGatewayError]) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0
        self.requests: list[LlmRequest] = []

    @property
    def provider(self) -> str:
        return "fake-provider"

    @property
    def model(self) -> str:
        return "fake-model"

    def complete(self, request: LlmRequest) -> LlmResponse:
        self.requests.append(request)
        self.calls += 1
        outcome = self._outcomes.pop(0) if self._outcomes else LlmProviderError("empty script")
        if isinstance(outcome, LlmGatewayError):
            raise outcome
        return outcome


def _llm_response() -> LlmResponse:
    return LlmResponse(
        text='{"summary": "ok"}',
        structured_output={"summary": "ok"},
        provider="fake-provider",
        model="fake-model",
        usage=LlmUsage(prompt_tokens=10, completion_tokens=4, total_tokens=14),
        finish_reason="stop",
        request_id="req-fake",
        latency_ms=2.0,
    )


def test_resilient_gateway_retries_transient_errors_and_emits_spans_and_logs() -> None:
    inner = _ScriptedGateway(
        [
            LlmTimeoutError("timeout 1"),
            LlmRateLimitError("rate limited"),
            _llm_response(),
        ]
    )
    sleeps: list[float] = []
    tracer = RecordingTracer()
    logs: list[tuple[str, dict[str, object]]] = []

    class _Logger:
        def info(self, event: str, **fields: object) -> None:
            logs.append((event, fields))

        def warning(self, event: str, **fields: object) -> None:
            logs.append((event, fields))

        def error(self, event: str, **fields: object) -> None:
            logs.append((event, fields))

    wrapper = ResilientLlmGateway(
        inner,
        retry_policy=LlmRetryPolicy(max_attempts=3, base_delay_seconds=1.0, max_delay_seconds=5.0, jitter_ratio=0.0),
        tracer=tracer,
        logger=_Logger(),
        sleep=sleeps.append,
    )
    response = wrapper.complete(_request(schema=SCHEMA))
    assert inner.calls == 3
    assert sleeps == [1.0, 2.0]
    assert response.attempts == 3
    assert response.usage.total_tokens == 14
    spans = tracer.spans("llm.chat")
    assert len(spans) == 3
    assert [span.attributes["outcome"] for span in spans] == ["error", "error", "success"]
    assert spans[0].attributes["error_code"] == "LLM_TIMEOUT"
    assert spans[1].attributes["error_code"] == "LLM_RATE_LIMIT"
    assert spans[2].attributes["input_tokens"] == 10
    assert spans[2].attributes["output_tokens"] == 4
    assert spans[2].attributes["provider"] == "fake-provider"
    assert spans[2].attributes["model"] == "fake-model"
    assert spans[2].attributes["prompt_version"] == "product@v1"
    assert spans[2].attributes["workflow_run_id"] == str(inner.requests[0].metadata.workflow_run_id)
    assert any(event == "llm_chat_retry_scheduled" for event, _ in logs)
    assert any(event == "llm_chat_succeeded" for event, _ in logs)
    assert all("super-secret" not in str(fields) for _, fields in logs)


@pytest.mark.parametrize(
    "error",
    [
        LlmAuthenticationError("bad auth"),
        LlmStructuredOutputError("bad schema"),
        LlmContextTooLargeError("too large"),
    ],
)
def test_resilient_gateway_does_not_retry_permanent_errors(error: LlmGatewayError) -> None:
    inner = _ScriptedGateway([error])
    sleeps: list[float] = []
    wrapper = ResilientLlmGateway(
        inner,
        retry_policy=LlmRetryPolicy(max_attempts=3, base_delay_seconds=1.0, jitter_ratio=0.0),
        sleep=sleeps.append,
    )
    with pytest.raises(type(error)):
        wrapper.complete(_request(schema=SCHEMA))
    assert inner.calls == 1
    assert sleeps == []


def test_resilient_gateway_enforces_prompt_output_tokens_cost_and_duration_budgets() -> None:
    inner = _ScriptedGateway([_llm_response()])
    wrapper = ResilientLlmGateway(
        inner,
        budget_policy=LlmBudgetPolicy(max_prompt_characters=30, max_output_tokens=100),
    )
    with pytest.raises(LlmContextTooLargeError):
        wrapper.complete(_request(schema=SCHEMA, prompt_chars=100))
    assert inner.calls == 0
    with pytest.raises(LlmBudgetExceededError):
        wrapper.complete(_request(schema=SCHEMA, prompt_chars=5, max_output_tokens=200))
    assert inner.calls == 0

    token_cost_response = _llm_response().model_copy(
        update={"usage": LlmUsage(prompt_tokens=100, completion_tokens=100, total_tokens=200, estimated_cost_usd=0.5)}
    )
    inner_tokens = _ScriptedGateway([token_cost_response])
    wrapper_tokens = ResilientLlmGateway(
        inner_tokens,
        budget_policy=LlmBudgetPolicy(max_total_tokens=100),
    )
    with pytest.raises(LlmBudgetExceededError):
        wrapper_tokens.complete(_request(schema=SCHEMA))
    assert inner_tokens.calls == 1

    inner_cost = _ScriptedGateway([token_cost_response])
    wrapper_cost = ResilientLlmGateway(
        inner_cost,
        budget_policy=LlmBudgetPolicy(max_estimated_cost_usd=0.1),
    )
    with pytest.raises(LlmBudgetExceededError):
        wrapper_cost.complete(_request(schema=SCHEMA))
    assert inner_cost.calls == 1

    monotonic_values = iter([0.0, 10.0, 10.0, 10.0])
    inner_duration = _ScriptedGateway([_llm_response()])
    wrapper_duration = ResilientLlmGateway(
        inner_duration,
        budget_policy=LlmBudgetPolicy(max_duration_seconds=5.0),
        monotonic=lambda: next(monotonic_values),
    )
    with pytest.raises(LlmBudgetExceededError):
        wrapper_duration.complete(_request(schema=SCHEMA))
    assert inner_duration.calls == 0


@pytest.mark.parametrize(
    ("agent_name", "schema"),
    [
        (AgentName.PRODUCT, ProductAgentOutput.model_json_schema()),
        (AgentName.SPECIFICATION, SpecificationAgentOutput.model_json_schema()),
        (AgentName.ARCHITECTURE, ArchitectureAgentOutput.model_json_schema()),
        (AgentName.PLANNING, PlanningAgentOutput.model_json_schema()),
    ],
)
def test_deterministic_gateway_returns_valid_outputs_for_each_cognitive_agent(
    agent_name: AgentName, schema: dict[str, Any]
) -> None:
    gateway = DeterministicLlmGateway()
    request = _request(schema=schema, agent=agent_name)
    response = gateway.complete(request)
    assert response.provider == "deterministic-fake"
    assert response.model == "deterministic-fake"
    assert response.structured_output is not None
    assert response.finish_reason == "stop"
    assert response.usage.total_tokens > 0
    again = gateway.complete(request)
    assert again.structured_output == response.structured_output


def test_llm_settings_require_explicit_real_provider_configuration() -> None:
    deterministic = LlmSettings(mode="deterministic")
    assert deterministic.mode == "deterministic"
    assert deterministic.model is None
    with pytest.raises(ValidationError):
        LlmSettings(mode="openai_compatible")
    with pytest.raises(ValidationError):
        LlmSettings(mode="openai_compatible", base_url="https://llm.example.test/v1", model="deepseek-v4.1")
    with pytest.raises(ValidationError):
        LlmSettings(
            mode="openai_compatible",
            base_url="https://llm.example.test/v1",
            model="deepseek-v4.1",
            api_key="   ",
        )
    configured = LlmSettings(
        mode="openai_compatible",
        base_url="https://llm.example.test/v1",
        model="deepseek-v4.1",
        api_key="super-secret-api-key",
        provider_name="opencode_go",
        max_attempts=2,
        timeout_seconds=15,
        max_prompt_characters=1000,
    )
    assert configured.provider_name == "opencode_go"
    assert configured.model == "deepseek-v4.1"
    assert "super-secret-api-key" not in repr(configured)
    assert configured.api_key is not None
    assert configured.api_key.get_secret_value() == "super-secret-api-key"
    gateway = build_llm_gateway(configured, transport=httpx.MockTransport(lambda request: httpx.Response(500)))
    assert gateway.provider == "opencode_go"
    assert gateway.model == "deepseek-v4.1"
    generation = llm_generation_config(configured)
    assert isinstance(generation, LlmGenerationConfig)
    assert generation.max_output_tokens == configured.max_output_tokens

    deterministic_gateway = build_llm_gateway(LlmSettings(mode="deterministic"))
    assert deterministic_gateway.provider == "deterministic-fake"
