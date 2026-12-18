from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import Engine

from ..human_approval.adapters.outbound.persistence.uow import (
    SqlAlchemyHumanApprovalUnitOfWorkFactory,
)
from ..human_approval.application.contracts import (
    CreateApprovalRequestCommand,
    PullRequestProposalContract,
)
from ..human_approval.application.ports import (
    ApprovalLogger,
    ApprovalMetrics,
    ArtifactStatusPort,
    ArtifactTargetValidity,
    IdentityProviderPort,
)
from ..human_approval.application.service import HumanApprovalService
from ..human_approval.domain.errors import (
    ArtifactStatusUnavailableError,
    HumanApprovalError,
)
from ..human_approval.domain.value_objects import (
    ArtifactTarget,
    DecisionOutcome,
    GateType,
    PullRequestProposal,
)
from ..shared.clock import Clock, SystemClock
from ..shared.ids import IdGenerator, Uuid4Generator
from ..shared.tracing import TechnicalTracer
from ..specification.application.dto import (
    ApprovalDecisionData,
    ApprovalRequestData,
)
from ..specification.application.engine import SpecificationEngine
from ..specification.application.errors import NotFoundError as SddNotFoundError
from ..specification.domain.value_objects import ApprovalDecisionOutcome
from ..workflow.application.errors import (
    ApprovalPortRejectedError,
    ApprovalPortUnavailableError,
)
from ..workflow.application.ports import (
    ApprovalGateHandle,
    ApprovalGateRequest,
)


class SpecificationArtifactStatusAdapter:
    """Adaptateur ArtifactStatusPort lisant l'état courant via le service de requête M2."""

    def __init__(self, specification_engine: SpecificationEngine | None = None) -> None:
        self._engine = specification_engine

    def bind(self, specification_engine: SpecificationEngine) -> None:
        self._engine = specification_engine

    def inspect(self, target: ArtifactTarget) -> ArtifactTargetValidity:
        engine = self._engine
        if engine is None:
            raise ArtifactStatusUnavailableError("specification engine is not bound")
        try:
            view = engine.get_artifact(target.artifact_id)
        except SddNotFoundError:
            return ArtifactTargetValidity(found=False, current=False, reason="artifact_not_found")
        except Exception as exc:
            raise ArtifactStatusUnavailableError(f"artifact query failed: {type(exc).__name__}") from exc
        versions = list(view.versions)
        latest = max(versions, key=lambda item: item.version_number)
        matching = next((item for item in versions if item.version_id == target.version_id), None)

        def make(
            *,
            current: bool,
            reason: str | None,
            status: str | None,
            freshness: str | None,
            usable: bool,
            found: bool = True,
        ) -> ArtifactTargetValidity:
            return ArtifactTargetValidity(
                found=found,
                current=current,
                reason=reason,
                artifact_type=view.artifact_type,
                status=status,
                freshness=freshness,
                usable=usable,
                latest_version=latest.version_number,
                latest_status=latest.status,
            )

        if matching is None:
            return make(
                current=False,
                reason="artifact_version_not_found",
                status=None,
                freshness=None,
                usable=False,
            )
        if (
            matching.version_number != target.version
            or matching.content_hash != target.content_hash
            or matching.schema_version != target.schema_version
        ):
            return make(
                current=False,
                reason="artifact_version_mismatch",
                status=matching.status,
                freshness=matching.freshness,
                usable=matching.usable,
            )
        if latest.version_id != target.version_id:
            return make(
                current=False,
                reason="artifact_superseded",
                status=matching.status,
                freshness=matching.freshness,
                usable=matching.usable,
            )
        if matching.status != "VALIDATED":
            return make(
                current=False,
                reason=f"artifact_status_{matching.status.lower()}",
                status=matching.status,
                freshness=matching.freshness,
                usable=matching.usable,
            )
        if matching.freshness != "FRESH":
            return make(
                current=False,
                reason="artifact_stale",
                status=matching.status,
                freshness=matching.freshness,
                usable=matching.usable,
            )
        return make(
            current=True,
            reason=None,
            status=matching.status,
            freshness=matching.freshness,
            usable=matching.usable,
        )


class HumanApprovalGatewayAdapter:
    """Adaptateur M2 ApprovalGateway adossé aux décisions persistées Human Approval (MVP-2)."""

    def __init__(self, service: HumanApprovalService) -> None:
        self._service = service

    def request_approval(self, request: ApprovalRequestData) -> str:
        del request
        raise RuntimeError(
            "MVP-2 approval requests are created by workflow gates via HumanApprovalService, "
            "not by M2 RequestArtifactApproval"
        )

    def get_decision(self, approval_ref: str) -> ApprovalDecisionData | None:
        context = self._service.get_decision_context(approval_ref)
        if context is None:
            return None
        request = context.request
        if request.content_hash is None or request.schema_version is None:
            return None
        decision = context.decision
        outcome = (
            ApprovalDecisionOutcome.APPROVED
            if decision.decision is DecisionOutcome.APPROVED
            else ApprovalDecisionOutcome.REJECTED
        )
        return ApprovalDecisionData(
            approval_ref=approval_ref,
            decision=outcome,
            content_hash=request.content_hash,
            schema_version=request.schema_version,
            approver_id=decision.operator_id,
            decided_at=decision.decided_at,
            expires_at=None,
            policy_version=request.policy_version,
            rationale=decision.comment,
        )


class WorkflowApprovalPortAdapter:
    """Adaptateur du port workflow vers les services applicatifs Human Approval."""

    def __init__(self, service: HumanApprovalService) -> None:
        self._service = service

    def request_approval(self, request: ApprovalGateRequest) -> ApprovalGateHandle:
        try:
            gate_type = GateType(request.gate_type)
        except ValueError as exc:
            raise ApprovalPortRejectedError(f"unknown gate type {request.gate_type!r}") from exc
        artifact_gate = gate_type in (GateType.SPEC, GateType.PLAN)
        proposal_contract = None
        proposal_hash = None
        if gate_type is GateType.PR and request.pr_proposal is not None:
            raw_proposal = {
                key: value
                for key, value in request.pr_proposal.items()
                if key not in ("proposal_hash", "schema_version")
            }
            proposal_contract = PullRequestProposalContract.model_validate(raw_proposal)
            proposal_payload = proposal_contract.model_dump(mode="json")
            proposal_payload["schema_version"] = "1"
            computed_hash = PullRequestProposal.from_payload(proposal_payload).content_hash()
            supplied_hash = request.pr_proposal.get("proposal_hash")
            if supplied_hash is not None and supplied_hash != computed_hash:
                raise ApprovalPortRejectedError("PR proposal hash does not match proposal content")
            proposal_hash = computed_hash
        command = CreateApprovalRequestCommand(
            workflow_run_id=request.workflow_run_id,
            workflow_step_id=request.workflow_step_id,
            workflow_step_name=request.step_name,
            gate_type=gate_type,
            scope_id=request.scope_id if artifact_gate else None,
            artifact_id=request.artifact_id if artifact_gate else None,
            artifact_type=request.artifact_type if artifact_gate else None,
            artifact_version=request.artifact_version if artifact_gate else None,
            artifact_version_id=request.artifact_version_id if artifact_gate else None,
            content_hash=request.content_hash if artifact_gate else None,
            schema_version=request.schema_version if artifact_gate else None,
            correlation_id=request.correlation_id,
            idempotency_key=request.idempotency_key,
            requested_by=request.requested_by,
            proposal=proposal_contract,
            proposal_hash=proposal_hash,
        )
        try:
            result = self._service.create_request(command)
        except HumanApprovalError as exc:
            raise ApprovalPortRejectedError(str(exc)) from exc
        except Exception as exc:
            raise ApprovalPortUnavailableError(f"human approval unavailable: {type(exc).__name__}") from exc
        return ApprovalGateHandle(
            request_id=str(result.request.id),
            status=result.request.status.value,
        )


def build_human_approval_service(
    *,
    engine: Engine,
    identity_provider: IdentityProviderPort,
    artifact_status_port: ArtifactStatusPort,
    clock: Clock | None = None,
    id_generator: IdGenerator | None = None,
    logger: ApprovalLogger | None = None,
    metrics: ApprovalMetrics | None = None,
    tracer: TechnicalTracer | None = None,
) -> HumanApprovalService:
    return HumanApprovalService(
        uow_factory=SqlAlchemyHumanApprovalUnitOfWorkFactory(engine),
        identity_provider=identity_provider,
        artifact_status_port=artifact_status_port,
        clock=clock if clock is not None else SystemClock(),
        id_generator=id_generator if id_generator is not None else Uuid4Generator(),
        logger=logger,
        metrics=metrics,
        tracer=tracer,
    )


__all__ = [
    "HumanApprovalGatewayAdapter",
    "SpecificationArtifactStatusAdapter",
    "WorkflowApprovalPortAdapter",
    "build_human_approval_service",
    "datetime",
    "UUID",
]
