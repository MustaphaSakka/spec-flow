from __future__ import annotations

from collections.abc import Mapping

from pydantic import ValidationError

from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.value_objects import AgentName
from .contracts import AgentContext, AgentInvocationError, AgentResult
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
        with self._tracer.start_span("agent.invocation", attributes) as span:
            try:
                raw_result = agent.invoke(context)
            except Exception as exc:
                span.record_exception(exc)
                span.set_attribute("outcome", "error")
                raise AgentInvocationError(f"agent invocation failed: {type(exc).__name__}") from exc
            try:
                result = raw_result if isinstance(raw_result, AgentResult) else AgentResult.model_validate(raw_result)
            except (ValidationError, TypeError, ValueError) as exc:
                span.record_exception(exc)
                span.set_attribute("outcome", "contract_rejected")
                raise AgentInvocationError("agent result violates contract") from exc
            if result.agent_name is not context.agent_name:
                span.set_attribute("outcome", "contract_rejected")
                raise AgentInvocationError("agent result name does not match invocation context")
            span.set_attribute("status", result.status.value)
            span.set_attribute("outcome", "OK" if result.status.value == "OK" else result.status.value)
            return result
