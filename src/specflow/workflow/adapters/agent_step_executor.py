from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256

from ...agent_execution.application.contracts import (
    AgentArtifactInput,
    AgentArtifactProposal,
    AgentArtifactRef,
    AgentContext,
    AgentInvocationError,
    AgentIssueContext,
    AgentResult,
    AgentWorkspaceContext,
)
from ...agent_execution.application.runtime import AgentRuntime
from ...agent_execution.domain.value_objects import (
    AGENT_ROLE_BY_NAME,
    AgentArtifactType,
    AgentName,
    AgentStatus,
)
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ...specification.domain.canonical import (
    canonicalize_content,
    compute_content_hash,
)
from ...specification.domain.errors import CanonicalizationError
from ..application.contracts import (
    ArtifactRefPayload,
    ProducedArtifactRef,
    ProducedExternalReference,
    StepExecutionRequest,
    StepExecutionResult,
    StepExecutorOutcome,
)
from ..application.errors import (
    SddOperationError,
    SddReferenceNotFoundError,
    SddUnavailableError,
)
from ..application.ports import (
    SddPort,
    StepExecutorPort,
    WorkspaceSnapshot,
    WorkspaceStepPort,
)

_STEP_AGENTS: dict[str, AgentName] = {
    "analyze": AgentName.PRODUCT,
    "specify": AgentName.SPECIFICATION,
    "architect": AgentName.ARCHITECTURE,
    "plan": AgentName.PLANNING,
    "implement": AgentName.CODING,
    "test": AgentName.TESTING,
    "review": AgentName.REVIEW,
    "create_pr": AgentName.PR,
}


_CONTENT_TYPES_BY_AGENT: dict[AgentName, frozenset[AgentArtifactType]] = {
    AgentName.PRODUCT: frozenset(),
    AgentName.SPECIFICATION: frozenset({AgentArtifactType.PRD}),
    AgentName.ARCHITECTURE: frozenset(
        {
            AgentArtifactType.PRD,
            AgentArtifactType.FUNCTIONAL_SPECIFICATION,
            AgentArtifactType.ARCHITECTURE_DOCUMENT,
            AgentArtifactType.TECHNICAL_SPECIFICATION,
        }
    ),
    AgentName.PLANNING: frozenset(
        {
            AgentArtifactType.FUNCTIONAL_SPECIFICATION,
            AgentArtifactType.ARCHITECTURE_DOCUMENT,
            AgentArtifactType.TECHNICAL_SPECIFICATION,
            AgentArtifactType.IMPLEMENTATION_PLAN,
        }
    ),
    AgentName.CODING: frozenset(
        {
            AgentArtifactType.PRD,
            AgentArtifactType.FUNCTIONAL_SPECIFICATION,
            AgentArtifactType.ARCHITECTURE_DOCUMENT,
            AgentArtifactType.TECHNICAL_SPECIFICATION,
            AgentArtifactType.IMPLEMENTATION_PLAN,
            AgentArtifactType.TASK,
        }
    ),
    AgentName.TESTING: frozenset(
        {
            AgentArtifactType.FUNCTIONAL_SPECIFICATION,
            AgentArtifactType.TECHNICAL_SPECIFICATION,
            AgentArtifactType.IMPLEMENTATION_PLAN,
            AgentArtifactType.TASK,
        }
    ),
    AgentName.REVIEW: frozenset(),
    AgentName.PR: frozenset(),
}


def _idempotency_key(request: StepExecutionRequest, suffix: str) -> str:
    digest = sha256(f"{request.workflow_run_id}:{request.step_name}:{request.attempt}:{suffix}".encode()).hexdigest()
    return f"mvp:{digest[:96]}"


class SimulatedAgentStepExecutor(StepExecutorPort):
    """Adaptateur StepExecutorPort MVP-1 : agents simulés + enregistrement via les services M2.

    Aucun appel LLM, GitHub ou sandbox. Les agents reçoivent un contexte borné et retournent
    un résultat structuré validé ; l'orchestrateur reste seul propriétaire des transitions.
    """

    def __init__(
        self,
        *,
        runtime: AgentRuntime,
        sdd: SddPort,
        caller_actor_id: str = "mvp-sim-agent",
        workspace_port: WorkspaceStepPort | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._runtime = runtime
        self._sdd = sdd
        self._caller_actor_id = caller_actor_id
        self._workspace_port = workspace_port
        self._tracer = tracer if tracer is not None else NoOpTracer()

    def execute(self, request: StepExecutionRequest) -> StepExecutionResult:
        agent_name = _STEP_AGENTS.get(request.step_name)
        if agent_name is None:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.PERMANENT_ERROR,
                error_code="UNKNOWN_STEP",
                error_message=f"no simulated agent configured for step {request.step_name!r}",
            )
        try:
            snapshots = self._sdd.list_artifacts(request.scope_id)
        except SddUnavailableError as exc:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                error_code="SDD_UNAVAILABLE",
                error_message=str(exc),
            )
        except SddOperationError as exc:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.PERMANENT_ERROR,
                error_code="SDD_OPERATION_REJECTED",
                error_message=str(exc),
            )
        content_types = _CONTENT_TYPES_BY_AGENT.get(agent_name, frozenset())
        context_artifacts_list: list[AgentArtifactInput] = []
        try:
            for snapshot in snapshots:
                artifact_type = AgentArtifactType(snapshot.artifact_type)
                content: dict[str, object] | None = None
                if artifact_type in content_types:
                    content = self._sdd.get_artifact_content(snapshot.artifact_id, snapshot.version)
                context_artifacts_list.append(
                    AgentArtifactInput(
                        artifact_type=artifact_type,
                        artifact_id=snapshot.artifact_id,
                        version_id=snapshot.version_id,
                        version=snapshot.version,
                        content_hash=snapshot.content_hash,
                        schema_version=snapshot.schema_version,
                        status=snapshot.status,
                        freshness=snapshot.freshness,
                        approval_valid=snapshot.approval_valid,
                        usable=snapshot.usable,
                        revision=snapshot.revision,
                        content=content,
                    )
                )
        except SddUnavailableError as exc:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                error_code="SDD_UNAVAILABLE",
                error_message=str(exc),
            )
        except (SddReferenceNotFoundError, SddOperationError) as exc:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.PERMANENT_ERROR,
                error_code="SDD_OPERATION_REJECTED",
                error_message=str(exc),
            )
        context_artifacts = tuple(context_artifacts_list)
        workspace_snapshot: WorkspaceSnapshot | None = None
        if self._workspace_port is not None and agent_name in (
            AgentName.CODING,
            AgentName.TESTING,
            AgentName.REVIEW,
            AgentName.PR,
        ):
            try:
                if agent_name is AgentName.CODING:
                    self._workspace_port.ensure_workspace(request.workflow_run_id, request.repository_id)
                    workspace_snapshot = self._workspace_port.activate_workspace(request.workflow_run_id)
                else:
                    workspace_snapshot = self._workspace_port.get_workspace(request.workflow_run_id)
                    if workspace_snapshot is None or workspace_snapshot.head_commit_sha is None:
                        return StepExecutionResult(
                            outcome=StepExecutorOutcome.PERMANENT_ERROR,
                            error_code="WORKSPACE_NOT_READY",
                            error_message="workspace or committed code change is missing",
                        )
                    if workspace_snapshot.status not in ("READY", "ACTIVE", "COMPLETED"):
                        return StepExecutionResult(
                            outcome=StepExecutorOutcome.PERMANENT_ERROR,
                            error_code="WORKSPACE_NOT_READY",
                            error_message=f"workspace status is {workspace_snapshot.status}",
                        )
            except Exception as exc:
                error_code = str(getattr(exc, "error_code", type(exc).__name__))
                transient = error_code in ("GIT_UNAVAILABLE", "GIT_TIMEOUT", "WORKSPACE_CLONE_FAILED")
                return StepExecutionResult(
                    outcome=(StepExecutorOutcome.TRANSIENT_ERROR if transient else StepExecutorOutcome.PERMANENT_ERROR),
                    error_code=error_code[:100],
                    error_message=str(exc)[:500],
                    details={"error_code": error_code[:100]},
                )
        workspace_context = None
        if (
            workspace_snapshot is not None
            and workspace_snapshot.head_commit_sha is not None
            and workspace_snapshot.base_commit_sha
        ):
            workspace_context = AgentWorkspaceContext(
                workspace_id=workspace_snapshot.workspace_id,
                repository_id=max(1, workspace_snapshot.repository_id),
                branch_name=workspace_snapshot.branch_name,
                base_commit_sha=workspace_snapshot.base_commit_sha,
                head_commit_sha=workspace_snapshot.head_commit_sha,
            )
        invocation_id = f"{request.workflow_run_id}:{request.step_name}:{request.attempt}"
        issue = self._issue_context(request)
        context = AgentContext(
            invocation_id=invocation_id,
            workflow_run_id=request.workflow_run_id,
            step_id=request.step_id,
            step_name=request.step_name,
            attempt=request.attempt,
            agent_name=agent_name,
            scope_id=request.scope_id,
            correlation_id=request.correlation_id,
            repository_id=request.repository_id if request.repository_id > 0 else 1,
            issue_number=request.issue_number if request.issue_number > 0 else 1,
            artifacts=context_artifacts,
            issue=issue,
            workspace=workspace_context,
            feedback=request.feedback,
            constraints=("bounded_context", "read_only_inputs", "sequential_single_agent"),
            locale="fr",
        )
        try:
            if agent_name is AgentName.CODING:
                with self._tracer.start_span(
                    "coding.task",
                    span_attributes(
                        workflow_run_id=str(request.workflow_run_id),
                        step_name=request.step_name,
                        attempt=request.attempt,
                        workspace_id=str(workspace_context.workspace_id) if workspace_context else None,
                        correlation_id=request.correlation_id,
                    ),
                ):
                    agent_result = self._runtime.invoke(context)
            else:
                agent_result = self._runtime.invoke(context)
        except AgentInvocationError as exc:
            return StepExecutionResult(
                outcome=(StepExecutorOutcome.TRANSIENT_ERROR if exc.retryable else StepExecutorOutcome.PERMANENT_ERROR),
                error_code=exc.error_code,
                error_message=str(exc),
                details={"error_code": exc.error_code, "retryable": exc.retryable},
            )
        if agent_result.status is AgentStatus.NEEDS_CLARIFICATION:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.NEEDS_CLARIFICATION,
                error_code="NEEDS_CLARIFICATION",
                feedback="; ".join(agent_result.questions) or agent_result.summary,
                details={"questions": list(agent_result.questions), "summary": agent_result.summary},
            )
        if agent_result.status is AgentStatus.REFUSED:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.REFUSED,
                error_code=agent_result.error_code or "REFUSED",
                feedback=agent_result.summary,
                details={"summary": agent_result.summary, "questions": list(agent_result.questions)},
            )
        if agent_result.status is AgentStatus.FAILED:
            failed_details: dict[str, object] = {"summary": agent_result.summary}
            if agent_result.invocation is not None:
                failed_details["invocation"] = agent_result.invocation.model_dump(mode="json")
            return StepExecutionResult(
                outcome=StepExecutorOutcome.PERMANENT_ERROR,
                error_code=agent_result.error_code or "AGENT_FAILED",
                error_message=agent_result.summary,
                feedback=agent_result.feedback,
                details=failed_details,
            )
        return self._persist_result(request, agent_name, context, agent_result)

    @staticmethod
    def _issue_context(request: StepExecutionRequest) -> AgentIssueContext | None:
        raw = request.issue_context
        if not isinstance(raw, dict):
            return None
        labels_raw = raw.get("labels")
        labels = tuple(str(item)[:100] for item in labels_raw[:50]) if isinstance(labels_raw, list) else ()
        title = str(raw.get("title") or "")[:512]
        body = str(raw.get("body") or "")[:16000]
        html_url = raw.get("html_url")
        state = raw.get("state")
        repository_full_name = raw.get("repository_full_name")
        return AgentIssueContext(
            title=title,
            body=body,
            labels=labels,
            html_url=str(html_url)[:500] if isinstance(html_url, str) and html_url else None,
            state=str(state)[:32] if isinstance(state, str) and state else None,
            repository_full_name=(
                str(repository_full_name)[:200]
                if isinstance(repository_full_name, str) and repository_full_name
                else None
            ),
        )

    @staticmethod
    def _provenance_kwargs(agent_result: AgentResult) -> dict[str, str]:
        metadata = agent_result.invocation
        if metadata is None:
            return {}
        model_name = f"{metadata.provider}:{metadata.model}"[:128]
        return {
            "agent_version": "mvp-3",
            "prompt_version": metadata.prompt_version[:128],
            "model": model_name,
        }

    def _persist_result(
        self,
        request: StepExecutionRequest,
        agent_name: AgentName,
        context: AgentContext,
        agent_result: AgentResult,
    ) -> StepExecutionResult:
        produced_artifacts: list[ProducedArtifactRef] = []
        produced_refs: list[ProducedExternalReference] = []
        created_refs: dict[str, AgentArtifactRef] = {}
        details = self._result_details(agent_result)
        provenance = self._provenance_kwargs(agent_result)
        try:
            for index, proposal in enumerate(agent_result.artifacts):
                outcome = self._persist_artifact(
                    request,
                    agent_name,
                    context,
                    proposal,
                    index,
                    created_refs,
                    provenance,
                )
                if isinstance(outcome, StepExecutionResult):
                    return outcome
                produced_artifacts.append(outcome)
                if outcome.status in ("VALIDATED", "APPROVED"):
                    created_refs[proposal.artifact_type.value] = AgentArtifactRef(
                        artifact_id=outcome.artifact_id,
                        version=outcome.version,
                        content_hash=outcome.content_hash,
                        schema_version=outcome.schema_version,
                    )
            for index, reference in enumerate(agent_result.external_references):
                produced = self._sdd.record_external_reference(
                    scope_id=request.scope_id,
                    kind=reference.kind.value,
                    external_id=reference.external_id,
                    external_version=reference.external_version,
                    content_hash=reference.content_hash,
                    source_context=reference.source_context,
                    caller_role=AGENT_ROLE_BY_NAME[agent_name],
                    caller_actor_id=self._caller_actor_id,
                    invocation_id=context.invocation_id,
                    idempotency_key=_idempotency_key(request, f"ref:{index}:{reference.kind.value}"),
                    agent_version=provenance.get("agent_version") if provenance else None,
                    prompt_version=provenance.get("prompt_version") if provenance else None,
                    model=provenance.get("model") if provenance else None,
                )
                produced_refs.append(produced)
        except SddUnavailableError as exc:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                error_code="SDD_UNAVAILABLE",
                error_message=str(exc),
            )
        except (SddReferenceNotFoundError, SddOperationError) as exc:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.PERMANENT_ERROR,
                error_code="SDD_OPERATION_REJECTED",
                error_message=str(exc),
            )
        if agent_name is AgentName.TESTING and agent_result.test_result is not None:
            test_outcome = agent_result.test_result.outcome or ("PASS" if agent_result.test_result.passed else "FAIL")
            if test_outcome == "FAIL":
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.NEEDS_CORRECTION,
                    error_code="TESTS_FAILED",
                    feedback=agent_result.test_result.summary,
                    artifacts=tuple(produced_artifacts),
                    external_references=tuple(produced_refs),
                    details=details,
                )
            if test_outcome == "BLOCKED":
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.NEEDS_CLARIFICATION,
                    error_code="TESTS_BLOCKED",
                    feedback=agent_result.test_result.summary,
                    artifacts=tuple(produced_artifacts),
                    external_references=tuple(produced_refs),
                    details=details,
                )
            if test_outcome == "ERROR":
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                    error_code="TESTS_ERROR",
                    feedback=agent_result.test_result.summary,
                    artifacts=tuple(produced_artifacts),
                    external_references=tuple(produced_refs),
                    details=details,
                )
        if agent_name is AgentName.REVIEW and agent_result.review_report is not None:
            if agent_result.review_report.conclusion == "CHANGES_REQUESTED":
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.NEEDS_CORRECTION,
                    error_code="CHANGES_REQUESTED",
                    feedback=agent_result.review_report.summary,
                    artifacts=tuple(produced_artifacts),
                    external_references=tuple(produced_refs),
                    details=details,
                )
        if agent_name is AgentName.PR and self._workspace_port is not None and agent_result.status is AgentStatus.OK:
            try:
                self._workspace_port.complete_workspace(request.workflow_run_id)
            except Exception as exc:
                error_code = str(getattr(exc, "error_code", type(exc).__name__))
                return StepExecutionResult(
                    outcome=StepExecutorOutcome.TRANSIENT_ERROR,
                    error_code=error_code[:100],
                    error_message=str(exc)[:500],
                    artifacts=tuple(produced_artifacts),
                    external_references=tuple(produced_refs),
                    details=details,
                )
        return StepExecutionResult(
            outcome=StepExecutorOutcome.SUCCEEDED,
            executor_ref=(
                f"llm:{agent_name.value}:{request.step_name}:{request.attempt}"
                if agent_result.invocation is not None
                else f"simulated:{agent_name.value}:{request.step_name}:{request.attempt}"
            ),
            feedback=agent_result.feedback,
            artifacts=tuple(produced_artifacts),
            external_references=tuple(produced_refs),
            details=details,
        )

    def _persist_artifact(
        self,
        request: StepExecutionRequest,
        agent_name: AgentName,
        context: AgentContext,
        proposal: AgentArtifactProposal,
        index: int,
        created_refs: Mapping[str, AgentArtifactRef],
        provenance: Mapping[str, str] | None = None,
    ) -> ProducedArtifactRef | StepExecutionResult:
        try:
            expected_hash = compute_content_hash(
                proposal.artifact_type.value,
                1,
                canonicalize_content(proposal.content),
            )
        except CanonicalizationError as exc:
            return StepExecutionResult(
                outcome=StepExecutorOutcome.PERMANENT_ERROR,
                error_code="INVALID_ARTIFACT_CONTENT",
                error_message=str(exc),
            )
        matching = [
            item
            for item in context.artifacts
            if item.artifact_type is proposal.artifact_type
            and item.content_hash == expected_hash
            and item.version_id is not None
        ]
        if matching:
            # Rejeu idempotent de la même exécution (run, step, attempt) : ne pas reproposer.
            replay = max(
                matching,
                key=lambda item: (item.freshness == "FRESH", item.version, str(item.artifact_id)),
            )
            assert replay.version_id is not None
            produced = ProducedArtifactRef(
                artifact_id=replay.artifact_id,
                artifact_type=replay.artifact_type.value,
                version_id=replay.version_id,
                version=replay.version,
                content_hash=replay.content_hash,
                schema_version=replay.schema_version,
                status=replay.status,
            )
        else:
            upstream_refs = self._resolve_upstream_refs(proposal, context, created_refs)
            existing = [item for item in context.artifacts if item.artifact_type is proposal.artifact_type]
            # Un type d'artefact unique (PRD, specs, plan) est versionné lors d'une correction.
            # Un type multi-instances (TASK) recrée de nouveaux artefacts à chaque tentative.
            reusable = existing[0] if len(existing) == 1 else None
            produced = self._sdd.propose_artifact_version(
                scope_id=request.scope_id,
                artifact_type=proposal.artifact_type.value,
                schema_version=1,
                content=proposal.content,
                caller_role=AGENT_ROLE_BY_NAME[agent_name],
                caller_actor_id=self._caller_actor_id,
                invocation_id=context.invocation_id,
                idempotency_key=_idempotency_key(request, f"propose:{index}:{proposal.artifact_type.value}"),
                artifact_id=reusable.artifact_id if reusable is not None else None,
                expected_version=reusable.revision if reusable is not None else None,
                upstream_refs=upstream_refs,
                agent_version=provenance.get("agent_version") if provenance else None,
                prompt_version=provenance.get("prompt_version") if provenance else None,
                model=provenance.get("model") if provenance else None,
            )
        if produced.status in ("VALIDATED", "APPROVED"):
            return ProducedArtifactRef(
                artifact_id=produced.artifact_id,
                artifact_type=produced.artifact_type,
                version_id=produced.version_id,
                version=produced.version,
                content_hash=produced.content_hash,
                schema_version=produced.schema_version,
                status=produced.status,
            )
        validation = self._sdd.submit_for_validation(
            artifact_id=produced.artifact_id,
            version_id=produced.version_id,
            caller_role=AGENT_ROLE_BY_NAME[agent_name],
            caller_actor_id=self._caller_actor_id,
            invocation_id=context.invocation_id,
            idempotency_key=_idempotency_key(request, f"validate:{index}:{proposal.artifact_type.value}"),
            agent_version=provenance.get("agent_version") if provenance else None,
            prompt_version=provenance.get("prompt_version") if provenance else None,
            model=provenance.get("model") if provenance else None,
        )
        if validation.outcome != "PASSED":
            return StepExecutionResult(
                outcome=StepExecutorOutcome.NEEDS_CORRECTION,
                error_code="ARTIFACT_VALIDATION_FAILED",
                error_message="; ".join(validation.findings) or "artifact validation failed",
                feedback="; ".join(validation.findings) or "artifact validation failed",
                artifacts=(produced,),
                details={
                    "validation": {
                        "outcome": validation.outcome,
                        "promoted": validation.promoted,
                        "findings": list(validation.findings),
                        "report_id": str(validation.report_id) if validation.report_id is not None else None,
                    }
                },
            )
        return ProducedArtifactRef(
            artifact_id=produced.artifact_id,
            artifact_type=produced.artifact_type,
            version_id=produced.version_id,
            version=produced.version,
            content_hash=produced.content_hash,
            schema_version=produced.schema_version,
            status="VALIDATED" if validation.promoted else "VALIDATED",
        )

    @staticmethod
    def _resolve_upstream_refs(
        proposal: AgentArtifactProposal,
        context: AgentContext,
        created_refs: Mapping[str, AgentArtifactRef],
    ) -> list[ArtifactRefPayload]:
        if proposal.upstream_refs:
            refs = proposal.upstream_refs
        else:
            defaults = SimulatedAgentStepExecutor._default_upstream_types(proposal.artifact_type)
            resolved: list[AgentArtifactRef] = []
            for artifact_type in defaults:
                created = created_refs.get(artifact_type.value)
                if created is not None:
                    resolved.append(created)
                    continue
                candidates = [
                    item
                    for item in context.artifacts
                    if item.artifact_type is artifact_type
                    and item.freshness == "FRESH"
                    and item.status in ("VALIDATED", "APPROVED")
                ]
                latest = max(candidates, key=lambda item: item.version, default=None)
                if latest is not None:
                    resolved.append(
                        AgentArtifactRef(
                            artifact_id=latest.artifact_id,
                            version=latest.version,
                            content_hash=latest.content_hash,
                            schema_version=latest.schema_version,
                        )
                    )
            refs = tuple(resolved)
        return [
            ArtifactRefPayload(
                artifact_id=ref.artifact_id,
                version=ref.version,
                content_hash=ref.content_hash,
                schema_version=ref.schema_version,
            )
            for ref in refs
        ]

    @staticmethod
    def _default_upstream_types(artifact_type: AgentArtifactType) -> tuple[AgentArtifactType, ...]:
        if artifact_type is AgentArtifactType.PRD:
            return ()
        if artifact_type is AgentArtifactType.FUNCTIONAL_SPECIFICATION:
            return (AgentArtifactType.PRD,)
        if artifact_type is AgentArtifactType.ARCHITECTURE_DOCUMENT:
            return (AgentArtifactType.FUNCTIONAL_SPECIFICATION,)
        if artifact_type is AgentArtifactType.TECHNICAL_SPECIFICATION:
            return (AgentArtifactType.FUNCTIONAL_SPECIFICATION, AgentArtifactType.ARCHITECTURE_DOCUMENT)
        if artifact_type is AgentArtifactType.IMPLEMENTATION_PLAN:
            return (
                AgentArtifactType.FUNCTIONAL_SPECIFICATION,
                AgentArtifactType.TECHNICAL_SPECIFICATION,
                AgentArtifactType.ARCHITECTURE_DOCUMENT,
            )
        if artifact_type is AgentArtifactType.TASK:
            return (AgentArtifactType.IMPLEMENTATION_PLAN,)
        return ()

    @staticmethod
    def _result_details(agent_result: AgentResult) -> dict[str, object]:
        details: dict[str, object] = {
            "agent_name": agent_result.agent_name.value,
            "status": agent_result.status.value,
            "summary": agent_result.summary,
            "confidence": agent_result.confidence,
            "questions": list(agent_result.questions),
        }
        if agent_result.invocation is not None:
            details["invocation"] = agent_result.invocation.model_dump(mode="json")
        if agent_result.test_result is not None:
            details["test_result"] = agent_result.test_result.model_dump(mode="json")
        if agent_result.review_report is not None:
            details["review_report"] = agent_result.review_report.model_dump(mode="json")
        if agent_result.pull_request is not None:
            details["pull_request"] = agent_result.pull_request.model_dump(mode="json")
        return details
