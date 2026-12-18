from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from .llm_contracts import LlmRequest, LlmResponse
from .llm_errors import (
    LlmBudgetExceededError,
    LlmContextTooLargeError,
    LlmGatewayError,
    LlmProviderError,
)
from .ports import LlmGateway


class LlmLogger(Protocol):
    def info(self, event: str, **fields: object) -> None: ...

    def warning(self, event: str, **fields: object) -> None: ...

    def error(self, event: str, **fields: object) -> None: ...


class LlmMetrics(Protocol):
    def increment(self, name: str, value: int = 1) -> None: ...

    def observe_seconds(self, name: str, seconds: float) -> None: ...


class _NullLlmLogger:
    def info(self, event: str, **fields: object) -> None:
        del event, fields

    def warning(self, event: str, **fields: object) -> None:
        del event, fields

    def error(self, event: str, **fields: object) -> None:
        del event, fields


class _NoOpLlmMetrics:
    def increment(self, name: str, value: int = 1) -> None:
        del name, value

    def observe_seconds(self, name: str, seconds: float) -> None:
        del name, seconds


@dataclass(frozen=True, slots=True)
class LlmRetryPolicy:
    max_attempts: int = 3
    base_delay_seconds: float = 1.0
    max_delay_seconds: float = 30.0
    jitter_ratio: float = 0.2

    def __post_init__(self) -> None:
        if self.max_attempts <= 0:
            raise ValueError("max_attempts must be positive")
        if self.base_delay_seconds < 0 or self.max_delay_seconds < 0:
            raise ValueError("retry delays must be non-negative")
        if self.max_delay_seconds < self.base_delay_seconds:
            raise ValueError("max_delay_seconds must be >= base_delay_seconds")
        if not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("jitter_ratio must be within [0, 1]")

    def delay_seconds(self, attempt: int, rng: random.Random) -> float:
        exponent = max(0, attempt - 1)
        base = min(self.max_delay_seconds, self.base_delay_seconds * (2**exponent))
        jitter = base * self.jitter_ratio * rng.uniform(-1.0, 1.0)
        return float(max(0.0, base + jitter))


@dataclass(frozen=True, slots=True)
class LlmBudgetPolicy:
    """Budgets par invocation logique (valeurs par défaut documentées, sans seuil métier caché)."""

    max_prompt_characters: int = 48_000
    max_output_tokens: int = 4096
    max_total_tokens: int | None = None
    max_estimated_cost_usd: float | None = None
    max_duration_seconds: float | None = 60.0

    def __post_init__(self) -> None:
        if self.max_prompt_characters <= 0:
            raise ValueError("max_prompt_characters must be positive")
        if self.max_output_tokens <= 0:
            raise ValueError("max_output_tokens must be positive")
        if self.max_total_tokens is not None and self.max_total_tokens <= 0:
            raise ValueError("max_total_tokens must be positive when set")
        if self.max_estimated_cost_usd is not None and self.max_estimated_cost_usd < 0:
            raise ValueError("max_estimated_cost_usd must be non-negative when set")
        if self.max_duration_seconds is not None and self.max_duration_seconds <= 0:
            raise ValueError("max_duration_seconds must be positive when set")


class ResilientLlmGateway:
    """Couche applicative autour d'un LlmGateway : budgets, timeouts, retries bornés, spans llm.chat."""

    def __init__(
        self,
        inner: LlmGateway,
        *,
        retry_policy: LlmRetryPolicy | None = None,
        budget_policy: LlmBudgetPolicy | None = None,
        tracer: TechnicalTracer | None = None,
        logger: LlmLogger | None = None,
        metrics: LlmMetrics | None = None,
        sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._inner = inner
        self._retry = retry_policy if retry_policy is not None else LlmRetryPolicy()
        self._budget = budget_policy if budget_policy is not None else LlmBudgetPolicy()
        self._tracer = tracer if tracer is not None else NoOpTracer()
        self._logger: LlmLogger = logger if logger is not None else _NullLlmLogger()
        self._metrics: LlmMetrics = metrics if metrics is not None else _NoOpLlmMetrics()
        self._sleep = sleep
        self._rng = rng if rng is not None else random.Random()
        self._monotonic = monotonic

    @property
    def inner(self) -> LlmGateway:
        return self._inner

    @property
    def provider(self) -> str:
        return self._inner.provider

    @property
    def model(self) -> str:
        return self._inner.model

    @property
    def retry_policy(self) -> LlmRetryPolicy:
        return self._retry

    @property
    def budget_policy(self) -> LlmBudgetPolicy:
        return self._budget

    def complete(self, request: LlmRequest) -> LlmResponse:
        prompt_chars = sum(len(message.content) for message in request.messages)
        if prompt_chars > self._budget.max_prompt_characters:
            self._metrics.increment("llm_context_rejected_total")
            raise LlmContextTooLargeError("LLM prompt exceeds configured character budget")
        if request.max_output_tokens > self._budget.max_output_tokens:
            self._metrics.increment("llm_budget_rejected_total")
            raise LlmBudgetExceededError("requested output tokens exceed configured budget")
        started = self._monotonic()
        last_error: LlmGatewayError | None = None
        for attempt in range(1, self._retry.max_attempts + 1):
            if self._budget.max_duration_seconds is not None and (
                self._monotonic() - started > self._budget.max_duration_seconds
            ):
                self._metrics.increment("llm_duration_budget_exceeded_total")
                raise LlmBudgetExceededError("LLM invocation exceeded configured duration budget")
            attributes = span_attributes(
                workflow_run_id=str(request.metadata.workflow_run_id),
                step_id=str(request.metadata.step_id),
                step_name=request.metadata.step_name,
                attempt=request.metadata.attempt,
                invocation_id=request.metadata.invocation_id,
                agent_name=request.metadata.agent_name.value,
                prompt_version=request.metadata.prompt_version,
                correlation_id=request.metadata.correlation_id,
                provider=self._inner.provider,
                model=request.model or self._inner.model,
                llm_attempt=attempt,
                prompt_characters=prompt_chars,
            )
            attempt_started = self._monotonic()
            with self._tracer.start_span("llm.chat", attributes) as span:
                try:
                    response = self._inner.complete(request)
                except LlmGatewayError as exc:
                    latency_ms = round((self._monotonic() - attempt_started) * 1000.0, 3)
                    span.set_attribute("outcome", "error")
                    span.set_attribute("error_code", exc.code.value)
                    span.set_attribute("retryable", exc.retryable)
                    span.set_attribute("latency_ms", latency_ms)
                    span.record_exception(exc)
                    self._metrics.increment("llm_chat_errors_total")
                    self._metrics.increment(f"llm_chat_error:{exc.code.value}")
                    self._logger.warning(
                        "llm_chat_failed",
                        workflow_run_id=str(request.metadata.workflow_run_id),
                        step_name=request.metadata.step_name,
                        attempt=request.metadata.attempt,
                        agent_name=request.metadata.agent_name.value,
                        prompt_version=request.metadata.prompt_version,
                        provider=self._inner.provider,
                        model=request.model or self._inner.model,
                        llm_attempt=attempt,
                        error_code=exc.code.value,
                        retryable=exc.retryable,
                        latency_ms=latency_ms,
                    )
                    last_error = exc
                    if not exc.retryable or attempt >= self._retry.max_attempts:
                        raise
                    delay = self._retry.delay_seconds(attempt, self._rng)
                    self._metrics.increment("llm_chat_retries_total")
                    self._logger.info(
                        "llm_chat_retry_scheduled",
                        workflow_run_id=str(request.metadata.workflow_run_id),
                        step_name=request.metadata.step_name,
                        attempt=request.metadata.attempt,
                        agent_name=request.metadata.agent_name.value,
                        llm_attempt=attempt,
                        delay_seconds=round(delay, 3),
                        error_code=exc.code.value,
                    )
                    self._sleep(delay)
                    continue
                except Exception as exc:
                    latency_ms = round((self._monotonic() - attempt_started) * 1000.0, 3)
                    normalized = LlmProviderError("unexpected LLM gateway error", retryable=False)
                    span.set_attribute("outcome", "error")
                    span.set_attribute("error_code", normalized.code.value)
                    span.set_attribute("latency_ms", latency_ms)
                    span.record_exception(normalized)
                    self._metrics.increment("llm_chat_errors_total")
                    self._logger.error(
                        "llm_gateway_unexpected_error",
                        workflow_run_id=str(request.metadata.workflow_run_id),
                        step_name=request.metadata.step_name,
                        agent_name=request.metadata.agent_name.value,
                        error_type=type(exc).__name__,
                    )
                    raise normalized from exc
                latency_ms = round((self._monotonic() - attempt_started) * 1000.0, 3)
                if (
                    self._budget.max_total_tokens is not None
                    and response.usage.total_tokens > self._budget.max_total_tokens
                ):
                    self._metrics.increment("llm_token_budget_exceeded_total")
                    raise LlmBudgetExceededError("LLM response exceeded configured token budget")
                if (
                    self._budget.max_estimated_cost_usd is not None
                    and response.usage.estimated_cost_usd is not None
                    and response.usage.estimated_cost_usd > self._budget.max_estimated_cost_usd
                ):
                    self._metrics.increment("llm_cost_budget_exceeded_total")
                    raise LlmBudgetExceededError("LLM response exceeded configured cost budget")
                if self._budget.max_duration_seconds is not None and (
                    self._monotonic() - started > self._budget.max_duration_seconds
                ):
                    self._metrics.increment("llm_duration_budget_exceeded_total")
                    raise LlmBudgetExceededError("LLM invocation exceeded configured duration budget")
                measured = response.model_copy(update={"attempts": attempt, "latency_ms": latency_ms})
                span.set_attribute("outcome", "success")
                span.set_attribute("provider", response.provider)
                span.set_attribute("model", response.model)
                span.set_attribute("input_tokens", response.usage.prompt_tokens)
                span.set_attribute("output_tokens", response.usage.completion_tokens)
                span.set_attribute("total_tokens", response.usage.total_tokens)
                if response.usage.estimated_cost_usd is not None:
                    span.set_attribute("estimated_cost_usd", response.usage.estimated_cost_usd)
                span.set_attribute("finish_reason", response.finish_reason or "unknown")
                span.set_attribute("latency_ms", latency_ms)
                self._metrics.increment("llm_chat_calls_total")
                self._metrics.increment("llm_tokens_total", measured.usage.total_tokens)
                self._metrics.observe_seconds("llm_chat_latency_seconds", measured.latency_ms / 1000.0)
                self._logger.info(
                    "llm_chat_succeeded",
                    workflow_run_id=str(request.metadata.workflow_run_id),
                    step_name=request.metadata.step_name,
                    attempt=request.metadata.attempt,
                    agent_name=request.metadata.agent_name.value,
                    prompt_version=request.metadata.prompt_version,
                    provider=response.provider,
                    model=response.model,
                    llm_attempt=attempt,
                    input_tokens=measured.usage.prompt_tokens,
                    output_tokens=measured.usage.completion_tokens,
                    total_tokens=measured.usage.total_tokens,
                    latency_ms=measured.latency_ms,
                )
                return measured
        if last_error is not None:  # pragma: no cover - boucle toujours retour ou lève
            raise last_error
        raise LlmProviderError("LLM gateway did not produce a response", retryable=False)  # pragma: no cover
