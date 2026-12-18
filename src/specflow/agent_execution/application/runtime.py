from __future__ import annotations

import time
from collections.abc import Mapping

from pydantic import ValidationError

from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.value_objects import AgentName
from .contracts import AgentContext, AgentInvocationError, AgentResult
from .llm_errors import LlmGatewayError
from .ports import AgentPort


class AgentRuntime:
    """Runtime minimal MVP-1 : résolution d'agent, appel borné et validation stricte de sortie.

    Le runtime n'accède ni à la persistance workflow, ni aux commandes de transition ;
    il ne fait qu'invoquer un agent et valider son contrat avant de retourner le résultat.
    """

    def __init__(
        self,
        agents: Mapping[AgentName, AgentPort],
        *,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._agents = dict(agents)
        self._tracer = tracer if tracer is not None else NoOpTracer()

    @property
    def agent_names(self) -> frozenset[AgentName]:
        return frozenset(self._agents)

    def invoke(self, context: AgentContext) -> AgentResult:
        agent = self._agents.get(context.agent_name)
        if agent is None:
            raise AgentInvocationError(f"agent not registered: {context.agent_name.value}")
        attributes = span_attributes(
            workflow_run_id=str(context.workflow_run_id),
            step_name=context.step_name,
            attempt=context.attempt,
            invocation_id=context.invocation_id,
            agent_name=context.agent_name.value,
            correlation_id=context.correlation_id,
        )
        started = time.perf_counter()
        with self._tracer.start_span("agent.invocation", attributes) as span:
            try:
                raw_result = agent.invoke(context)
            except LlmGatewayError as exc:
                span.set_attribute("outcome", "llm_error")
                span.set_attribute("error_code", exc.code.value)
                span.set_attribute("retryable", exc.retryable)
                span.set_attribute("latency_ms", round((time.perf_counter() - started) * 1000.0, 3))
                raise AgentInvocationError(
                    f"llm gateway error: {exc.code.value}",
                    error_code=exc.code.value,
                    retryable=exc.retryable,
                ) from exc
            except AgentInvocationError as exc:
                span.record_exception(exc)
                span.set_attribute("outcome", "error")
                span.set_attribute("error_code", exc.error_code)
                raise
            except Exception as exc:
                span.record_exception(exc)
                span.set_attribute("outcome", "error")
                span.set_attribute("error_code", "AGENT_INVOCATION_ERROR")
                span.set_attribute("error_type", type(exc).__name__)
                raise AgentInvocationError(
                    f"agent invocation failed: {type(exc).__name__}",
                    error_code="AGENT_INVOCATION_ERROR",
                    retryable=False,
                ) from exc
            try:
                result = raw_result if isinstance(raw_result, AgentResult) else AgentResult.model_validate(raw_result)
            except (ValidationError, TypeError, ValueError) as exc:
                span.record_exception(exc)
                span.set_attribute("outcome", "contract_rejected")
                span.set_attribute("error_code", "AGENT_CONTRACT_REJECTED")
                raise AgentInvocationError(
                    "agent result violates contract",
                    error_code="AGENT_CONTRACT_REJECTED",
                    retryable=False,
                ) from exc
            if result.agent_name is not context.agent_name:
                span.set_attribute("outcome", "contract_rejected")
                span.set_attribute("error_code", "AGENT_NAME_MISMATCH")
                raise AgentInvocationError(
                    "agent result name does not match invocation context",
                    error_code="AGENT_NAME_MISMATCH",
                    retryable=False,
                )
            span.set_attribute("status", result.status.value)
            span.set_attribute("outcome", "OK" if result.status.value == "OK" else result.status.value)
            span.set_attribute("latency_ms", round((time.perf_counter() - started) * 1000.0, 3))
            metadata = result.invocation
            if metadata is not None:
                span.set_attribute("provider", metadata.provider)
                span.set_attribute("model", metadata.model)
                span.set_attribute("prompt_version", metadata.prompt_version)
                span.set_attribute("input_tokens", metadata.input_tokens)
                span.set_attribute("output_tokens", metadata.output_tokens)
                span.set_attribute("total_tokens", metadata.total_tokens)
                span.set_attribute("llm_attempts", metadata.attempts)
                if metadata.estimated_cost_usd is not None:
                    span.set_attribute("estimated_cost_usd", metadata.estimated_cost_usd)
            if result.error_code is not None:
                span.set_attribute("error_code", result.error_code)
            return result
