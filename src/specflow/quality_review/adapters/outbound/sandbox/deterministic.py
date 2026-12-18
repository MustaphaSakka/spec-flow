from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from .....shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ....application.contracts import SandboxExecutionRequest, SandboxExecutionResult
from ....application.ports import SandboxPort
from ....domain.value_objects import SandboxRunStatus


@dataclass(frozen=True, slots=True)
class ScriptedSandboxOutcome:
    status: SandboxRunStatus
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 1
    timed_out: bool = False
    resource_limited: bool = False
    error_code: str | None = None


class DeterministicSandboxAdapter(SandboxPort):
    """Double de test CI : aucun processus hôte ni Docker, résultats explicitement scriptés."""

    def __init__(
        self,
        *,
        outcomes: Mapping[str, Sequence[ScriptedSandboxOutcome]] | None = None,
        handler: Callable[[SandboxExecutionRequest], SandboxExecutionResult] | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._outcomes = {key: list(value) for key, value in (outcomes or {}).items()}
        self._calls: dict[str, int] = {}
        self._handler = handler
        self._tracer = tracer if tracer is not None else NoOpTracer()

    def execute(self, request: SandboxExecutionRequest) -> SandboxExecutionResult:
        with self._tracer.start_span(
            "sandbox.execute",
            span_attributes(
                execution_id=str(request.execution_id),
                workflow_run_id=str(request.workflow_run_id),
                workspace_id=str(request.workspace_id),
                command_id=request.command_id,
                image="deterministic-sandbox",
                workspace_read_only=request.workspace_read_only,
            ),
        ) as span:
            if self._handler is not None:
                result = self._handler(request)
            else:
                sequence = self._outcomes.get(request.command_id)
                if not sequence:
                    result = SandboxExecutionResult(
                        execution_id=request.execution_id,
                        status=SandboxRunStatus.ERROR,
                        error_code="NO_SCRIPTED_SANDBOX_OUTCOME",
                    )
                else:
                    index = self._calls.get(request.command_id, 0)
                    self._calls[request.command_id] = index + 1
                    outcome = sequence[min(index, len(sequence) - 1)]
                    result = SandboxExecutionResult(
                        execution_id=request.execution_id,
                        status=outcome.status,
                        exit_code=outcome.exit_code,
                        stdout=outcome.stdout,
                        stderr=outcome.stderr,
                        duration_ms=outcome.duration_ms,
                        timed_out=outcome.timed_out,
                        resource_limited=outcome.resource_limited,
                        error_code=outcome.error_code,
                    )
            span.set_attribute("status", result.status.value)
            if result.exit_code is not None:
                span.set_attribute("exit_code", result.exit_code)
            span.set_attribute("duration_ms", result.duration_ms)
            return result
