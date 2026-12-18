from __future__ import annotations

import json
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.errors import (
    ApprovalIdempotencyConflictError,
    ApprovalRequestAlreadyDecidedError,
    ApprovalRequestNotFoundError,
    ArtifactStatusUnavailableError,
    HumanApprovalError,
    IdentityProviderUnavailableError,
    InvalidApprovalRequestError,
    OperatorNotFoundError,
    StaleArtifactError,
    UnauthorizedOperatorError,
)
from ..domain.model import (
    ApprovalDecision,
    ApprovalHistoryEntry,
    ApprovalRequest,
)
from ..domain.value_objects import (
    ApprovalStatus,
    ArtifactTarget,
    DecisionOutcome,
    GateType,
    OperatorPrincipal,
    PullRequestProposal,
    validate_comment,
)
from .contracts import (
    ApprovalDecisionContextView,
    ApprovalDecisionView,
    ApprovalHistoryView,
    ApprovalOutboxEvent,
    ApprovalRequestDetailView,
    ApprovalRequestView,
    ArtifactAssociationView,
    CreateApprovalRequestCommand,
    CreateApprovalResult,
    DecideApprovalCommand,
    DecideApprovalResult,
    PrApprovalStateView,
    PullRequestProposalContract,
    StoredApprovalCommand,
)
from .ports import (
    ApprovalLogger,
    ApprovalMetrics,
    ArtifactStatusPort,
    ArtifactTargetValidity,
    HumanApprovalUnitOfWorkFactory,
    IdentityProviderPort,
    NoOpApprovalMetrics,
    NullApprovalLogger,
)


def _canonical_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return "sha256:" + sha256(encoded).hexdigest()


def _payload_hash(model: Any) -> str:
    return _canonical_hash(model.model_dump(mode="json"))


def _request_hash(request: ApprovalRequest) -> str:
    target = None
    if request.target is not None:
        target = {
            "scope_id": str(request.target.scope_id),
            "artifact_id": str(request.target.artifact_id),
            "artifact_type": request.target.artifact_type,
            "version": request.target.version,
            "version_id": str(request.target.version_id),
            "content_hash": request.target.content_hash,
            "schema_version": request.target.schema_version,
        }
    return _canonical_hash(
        {
            "workflow_run_id": str(request.workflow_run_id),
            "workflow_step_id": str(request.workflow_step_id) if request.workflow_step_id else None,
            "workflow_step_name": request.workflow_step_name,
            "gate_type": request.gate_type.value,
            "target": target,
            "requested_by": request.requested_by,
            "policy_version": request.policy_version,
            "idempotency_key": request.idempotency_key,
            "correlation_id": request.correlation_id,
            "proposal": request.proposal.to_payload() if request.proposal is not None else None,
        }
    )


def _proposal_contract(proposal: PullRequestProposal | None) -> PullRequestProposalContract | None:
    if proposal is None:
        return None
    payload = proposal.to_payload()
    payload.pop("schema_version", None)
    return PullRequestProposalContract.model_validate(payload)


def _request_view(request: ApprovalRequest) -> ApprovalRequestView:
    target = request.target
    return ApprovalRequestView(
        id=request.id,
        workflow_run_id=request.workflow_run_id,
        workflow_step_id=request.workflow_step_id,
        workflow_step_name=request.workflow_step_name,
        gate_type=request.gate_type,
        target_type=request.target_type,
        status=request.status,
        scope_id=target.scope_id if target is not None else None,
        artifact_id=target.artifact_id if target is not None else None,
        artifact_type=target.artifact_type if target is not None else None,
        artifact_version=target.version if target is not None else None,
        artifact_version_id=target.version_id if target is not None else None,
        content_hash=target.content_hash if target is not None else None,
        schema_version=target.schema_version if target is not None else None,
        correlation_id=request.correlation_id,
        requested_by=request.requested_by,
        policy_version=request.policy_version,
        idempotency_key=request.idempotency_key,
        created_at=request.created_at,
        decided_at=request.decided_at,
        proposal=_proposal_contract(request.proposal),
        proposal_hash=request.proposal_hash,
    )


def _decision_view(decision: ApprovalDecision) -> ApprovalDecisionView:
    return ApprovalDecisionView(
        id=decision.id,
        request_id=decision.request_id,
        operator_id=decision.operator_id,
        operator_roles=decision.operator_roles,
        decision=decision.decision,
        comment=decision.comment,
        decided_at=decision.decided_at,
    )


def _history_view(entry: ApprovalHistoryEntry) -> ApprovalHistoryView:
    return ApprovalHistoryView(
        sequence=entry.sequence,
        id=entry.id,
        request_id=entry.request_id,
        occurred_at=entry.occurred_at,
        actor_id=entry.actor_id,
        actor_kind=entry.actor_kind,
        action=entry.action,
        status_from=entry.status_from,
        status_to=entry.status_to,
        details=dict(entry.details),
    )


class HumanApprovalService:
    """Services applicatifs du bounded context Human Approval (MVP-2)."""

    def __init__(
        self,
        *,
        uow_factory: HumanApprovalUnitOfWorkFactory,
        identity_provider: IdentityProviderPort,
        artifact_status_port: ArtifactStatusPort,
        clock: Clock,
        id_generator: IdGenerator,
        logger: ApprovalLogger | None = None,
        metrics: ApprovalMetrics | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._identity_provider = identity_provider
        self._artifact_status = artifact_status_port
        self._clock = clock
        self._ids = id_generator
        self._logger = logger if logger is not None else NullApprovalLogger()
        self._metrics = metrics if metrics is not None else NoOpApprovalMetrics()
        self._tracer = tracer if tracer is not None else NoOpTracer()

    # --------------------------------------------------------------- commands

    def create_request(self, command: CreateApprovalRequestCommand) -> CreateApprovalResult:
        now = self._clock.now()
        request = self._build_request(command, now)
        payload_hash = _payload_hash(command)
        started_span = (
            "approval.request",
            span_attributes(
                workflow_run_id=str(request.workflow_run_id),
                gate_type=request.gate_type.value,
                correlation_id=request.correlation_id,
            ),
        )
        with self._tracer.start_span(started_span[0], started_span[1]) as span:
            uow = self._uow_factory.create()
            uow.begin()
            try:
                cached = uow.get_command(command.idempotency_key)
                if cached is not None:
                    self._validate_cached_command(
                        cached, command_type="CreateApprovalRequest", payload_hash=payload_hash
                    )
                    result = CreateApprovalResult.model_validate(cached.result)
                    uow.commit()
                    span.set_attribute("outcome", "replayed")
                    return CreateApprovalResult(request=result.request, created=False)
                inserted = uow.insert_request_if_absent(request)
                if not inserted:
                    existing = uow.find_request_by_idempotency_key(command.idempotency_key)
                    if existing is None:
                        raise HumanApprovalError("approval request idempotency conflict")
                    if existing.request_hash != request.request_hash:
                        raise ApprovalIdempotencyConflictError(
                            "idempotency key already used with a different approval request"
                        )
                    uow.commit()
                    span.set_attribute("outcome", "existing")
                    return CreateApprovalResult(request=_request_view(existing), created=False)
                result = CreateApprovalResult(request=_request_view(request), created=True)
                uow.append_history(
                    ApprovalHistoryEntry(
                        id=self._ids.new_uuid(),
                        request_id=request.id,
                        occurred_at=now,
                        actor_id=request.requested_by,
                        actor_kind="SYSTEM",
                        action="approval.requested",
                        status_from=None,
                        status_to=ApprovalStatus.PENDING,
                        details={
                            "gate_type": request.gate_type.value,
                            "workflow_run_id": str(request.workflow_run_id),
                            "workflow_step_name": request.workflow_step_name,
                            "artifact_id": str(request.target.artifact_id) if request.target else None,
                            "artifact_version": request.target.version if request.target else None,
                            "content_hash": request.target.content_hash if request.target else None,
                            "proposal_hash": request.proposal_hash,
                            "repository_full_name": (
                                request.proposal.repository_full_name if request.proposal else None
                            ),
                            "source_branch": request.proposal.source_branch if request.proposal else None,
                            "base_branch": request.proposal.base_branch if request.proposal else None,
                            "commit_sha": request.proposal.commit_sha if request.proposal else None,
                        },
                    )
                )
                uow.append_event(self._requested_event(request))
                uow.save_command(
                    StoredApprovalCommand(
                        idempotency_key=command.idempotency_key,
                        command_type="CreateApprovalRequest",
                        actor_id=command.requested_by,
                        payload_hash=payload_hash,
                        result=result.model_dump(mode="json"),
                        created_at=now,
                    )
                )
                uow.commit()
            except Exception:
                uow.rollback()
                raise
            span.set_attribute("request_id", str(request.id))
            span.set_attribute("outcome", "created")
            self._metrics.increment("approval_requests_created_total")
            self._logger.info(
                "approval_request_created",
                request_id=str(request.id),
                workflow_run_id=str(request.workflow_run_id),
                gate_type=request.gate_type.value,
                correlation_id=request.correlation_id,
            )
            return result

    def decide(self, command: DecideApprovalCommand) -> DecideApprovalResult:
        principal = self._resolve_principal(command.operator_id)
        payload_hash = _payload_hash(command)
        with self._tracer.start_span(
            "approval.decide",
            span_attributes(request_id=str(command.request_id), operator_id=command.operator_id),
        ) as span:
            uow = self._uow_factory.create()
            uow.begin()
            try:
                request = uow.get_request(command.request_id, for_update=True)
                if request is None:
                    raise ApprovalRequestNotFoundError(f"approval request {command.request_id} not found")
                if request.gate_type is GateType.PR and principal.operator_id == request.requested_by:
                    raise UnauthorizedOperatorError("an agent or requester cannot self-approve a PR gate")
                if not principal.can_decide(request.gate_type):
                    self._logger.warning(
                        "approval_decision_unauthorized",
                        request_id=str(request.id),
                        operator_id=principal.operator_id,
                        gate_type=request.gate_type.value,
                    )
                    raise UnauthorizedOperatorError(
                        f"operator {principal.operator_id!r} is not authorized to decide "
                        f"{request.gate_type.value} gates"
                    )
                span.set_attribute("gate_type", request.gate_type.value)
                span.set_attribute("workflow_run_id", str(request.workflow_run_id))
                if request.proposal_hash is not None:
                    span.set_attribute("proposal_hash", request.proposal_hash)
                cached = uow.get_command(command.idempotency_key)
                if cached is not None:
                    self._validate_cached_command(cached, command_type="DecideApproval", payload_hash=payload_hash)
                    result = DecideApprovalResult.model_validate(cached.result)
                    uow.commit()
                    span.set_attribute("outcome", "replayed")
                    return DecideApprovalResult(request=result.request, decision=result.decision, created=False)
                if request.status is not ApprovalStatus.PENDING:
                    raise ApprovalRequestAlreadyDecidedError(
                        f"approval request {request.id} is already {request.status.value}"
                    )
                if request.target is not None:
                    validity = self._inspect_artifact(request.target)
                    if not validity.found:
                        raise StaleArtifactError(validity.reason or "artifact_not_found")
                    if not validity.current:
                        raise StaleArtifactError(validity.reason or "artifact_is_stale")
                decided_at = self._clock.now()
                decision = ApprovalDecision.create(
                    decision_id=self._ids.new_uuid(),
                    request_id=request.id,
                    principal=principal,
                    decision=command.decision,
                    comment=validate_comment(command.comment),
                    decided_at=decided_at,
                )
                updated = request.apply_decision(decision.decision, decided_at)
                if not uow.update_request_status(updated):
                    raise ApprovalRequestAlreadyDecidedError("approval request has already been decided")
                uow.insert_decision(decision)
                uow.append_history(
                    ApprovalHistoryEntry(
                        id=self._ids.new_uuid(),
                        request_id=request.id,
                        occurred_at=decided_at,
                        actor_id=principal.operator_id,
                        actor_kind="HUMAN",
                        action=f"approval.{decision.decision.value.lower()}",
                        status_from=ApprovalStatus.PENDING,
                        status_to=updated.status,
                        details={
                            "gate_type": request.gate_type.value,
                            "workflow_run_id": str(request.workflow_run_id),
                            "operator_roles": list(decision.operator_roles),
                            "comment": decision.comment,
                            "decision_id": str(decision.id),
                            "proposal_hash": request.proposal_hash,
                            "commit_sha": request.proposal.commit_sha if request.proposal else None,
                            "source_branch": request.proposal.source_branch if request.proposal else None,
                            "base_branch": request.proposal.base_branch if request.proposal else None,
                        },
                    )
                )
                event = self._decision_event(request=updated, decision=decision)
                uow.append_event(event)
                result = DecideApprovalResult(
                    request=_request_view(updated),
                    decision=_decision_view(decision),
                    created=True,
                )
                uow.save_command(
                    StoredApprovalCommand(
                        idempotency_key=command.idempotency_key,
                        command_type="DecideApproval",
                        actor_id=principal.operator_id,
                        payload_hash=payload_hash,
                        result=result.model_dump(mode="json"),
                        created_at=decided_at,
                    )
                )
                uow.commit()
            except Exception:
                uow.rollback()
                raise
            span.set_attribute("decision", decision.decision.value)
            span.set_attribute("outcome", "decided")
            self._metrics.increment("approval_decisions_total")
            self._logger.info(
                "approval_decision_recorded",
                request_id=str(request.id),
                workflow_run_id=str(request.workflow_run_id),
                gate_type=request.gate_type.value,
                operator_id=principal.operator_id,
                decision=decision.decision.value,
                correlation_id=request.correlation_id,
            )
            return result

    # ---------------------------------------------------------------- queries

    def list_pending_requests(self, operator_id: str) -> list[ApprovalRequestView]:
        self._require_read(operator_id)
        uow = self._uow_factory.create()
        uow.begin()
        try:
            requests = uow.list_pending_requests()
            uow.commit()
            return [_request_view(item) for item in requests]
        except Exception:
            uow.rollback()
            raise

    def get_request(self, operator_id: str, request_id: UUID) -> ApprovalRequestDetailView:
        self._require_read(operator_id)
        uow = self._uow_factory.create()
        uow.begin()
        try:
            request = uow.get_request(request_id)
            if request is None:
                raise ApprovalRequestNotFoundError(f"approval request {request_id} not found")
            decision = uow.get_decision(request_id)
            uow.commit()
            return ApprovalRequestDetailView(
                request=_request_view(request),
                decision=_decision_view(decision) if decision is not None else None,
            )
        except Exception:
            uow.rollback()
            raise

    def get_artifact_association(self, operator_id: str, request_id: UUID) -> ArtifactAssociationView:
        self._require_read(operator_id)
        detail = self.get_request(operator_id, request_id)
        request = detail.request
        if request.artifact_id is None or request.artifact_version_id is None:
            return ArtifactAssociationView(
                request_id=request.id,
                gate_type=request.gate_type,
                has_artifact=False,
                artifact_id=None,
                artifact_type=None,
                version=None,
                version_id=None,
                content_hash=None,
                schema_version=None,
                exists=False,
                current=False,
                status=None,
                freshness=None,
                usable=False,
                stale_reason="no_artifact_for_gate",
                latest_version=None,
                latest_status=None,
            )
        target = ArtifactTarget(
            scope_id=request.scope_id,  # type: ignore[arg-type]
            artifact_id=request.artifact_id,
            artifact_type=request.artifact_type or "",
            version=request.artifact_version or 0,
            version_id=request.artifact_version_id,
            content_hash=request.content_hash or "",
            schema_version=request.schema_version or 0,
        )
        validity = self._inspect_artifact(target)
        return ArtifactAssociationView(
            request_id=request.id,
            gate_type=request.gate_type,
            has_artifact=True,
            artifact_id=request.artifact_id,
            artifact_type=request.artifact_type,
            version=request.artifact_version,
            version_id=request.artifact_version_id,
            content_hash=request.content_hash,
            schema_version=request.schema_version,
            exists=validity.found,
            current=validity.current,
            status=validity.status,
            freshness=validity.freshness,
            usable=validity.usable,
            stale_reason=validity.reason,
            latest_version=validity.latest_version,
            latest_status=validity.latest_status,
        )

    def list_history(self, operator_id: str, request_id: UUID | None = None) -> list[ApprovalHistoryView]:
        self._require_read(operator_id)
        uow = self._uow_factory.create()
        uow.begin()
        try:
            if request_id is not None and uow.get_request(request_id) is None:
                raise ApprovalRequestNotFoundError(f"approval request {request_id} not found")
            entries = uow.list_history(request_id)
            uow.commit()
            return [_history_view(item) for item in entries]
        except Exception:
            uow.rollback()
            raise

    def list_pr_approvals(self, workflow_run_id: UUID) -> list[PrApprovalStateView]:
        """État des demandes PR persistées pour un workflow (lecture technique pour l'orchestration PR)."""
        uow = self._uow_factory.create()
        uow.begin()
        try:
            requests = uow.list_requests_for_workflow(workflow_run_id)
            states: list[PrApprovalStateView] = []
            for request in requests:
                if request.gate_type is not GateType.PR or request.proposal is None:
                    continue
                decision = uow.get_decision(request.id)
                states.append(
                    PrApprovalStateView(
                        request_id=request.id,
                        workflow_run_id=request.workflow_run_id,
                        status=request.status,
                        proposal=_proposal_contract(request.proposal)
                        or PullRequestProposalContract.model_validate(request.proposal.to_payload()),
                        proposal_hash=request.proposal.content_hash(),
                        requested_by=request.requested_by,
                        decided_by=decision.operator_id if decision is not None else None,
                        decided_at=request.decided_at,
                    )
                )
            uow.commit()
            return states
        except Exception:
            uow.rollback()
            raise

    def get_decision_context(self, request_ref: str) -> ApprovalDecisionContextView | None:
        """Contexte decision + cible pour le pont M2 (lecture technique, sans autorisation opérateur)."""
        try:
            request_id = UUID(request_ref)
        except ValueError:
            return None
        uow = self._uow_factory.create()
        uow.begin()
        try:
            request = uow.get_request(request_id)
            if request is None:
                uow.commit()
                return None
            decision = uow.get_decision(request_id)
            uow.commit()
            if decision is None:
                return None
            return ApprovalDecisionContextView(request=_request_view(request), decision=_decision_view(decision))
        except Exception:
            uow.rollback()
            raise

    def get_decision_by_request_ref(self, request_ref: str) -> ApprovalDecisionView | None:
        """Lecture technique pour l'adaptateur M2 ApprovalGateway (pont SDD)."""
        try:
            request_id = UUID(request_ref)
        except ValueError:
            return None
        uow = self._uow_factory.create()
        uow.begin()
        try:
            decision = uow.get_decision(request_id)
            uow.commit()
            return _decision_view(decision) if decision is not None else None
        except Exception:
            uow.rollback()
            raise

    # --------------------------------------------------------------- internals

    @staticmethod
    def _validate_cached_command(
        cached: StoredApprovalCommand,
        *,
        command_type: str,
        payload_hash: str,
    ) -> None:
        if cached.command_type != command_type or cached.payload_hash != payload_hash:
            raise ApprovalIdempotencyConflictError("idempotency key already used for a different command or payload")

    def _build_request(self, command: CreateApprovalRequestCommand, now: datetime) -> ApprovalRequest:
        target: ArtifactTarget | None = None
        proposal: PullRequestProposal | None = None
        if command.proposal is not None:
            if command.gate_type is not GateType.PR:
                raise InvalidApprovalRequestError("only PR gate approval requests may bind a PR proposal")
            proposal_payload = command.proposal.model_dump(mode="json")
            proposal_payload["schema_version"] = "1"
            proposal = PullRequestProposal.from_payload(proposal_payload)
            expected_hash = proposal.content_hash()
            if command.proposal_hash is not None and command.proposal_hash != expected_hash:
                raise InvalidApprovalRequestError("PR proposal hash does not match proposal content")
        if command.gate_type in (GateType.SPEC, GateType.PLAN):
            required = (
                command.scope_id,
                command.artifact_id,
                command.artifact_type,
                command.artifact_version,
                command.artifact_version_id,
                command.content_hash,
                command.schema_version,
            )
            if any(item is None for item in required):
                raise InvalidApprovalRequestError("SPEC/PLAN approval request requires complete artifact reference")
            assert command.scope_id is not None
            assert command.artifact_id is not None
            assert command.artifact_type is not None
            assert command.artifact_version is not None
            assert command.artifact_version_id is not None
            assert command.content_hash is not None
            assert command.schema_version is not None
            target = ArtifactTarget(
                scope_id=command.scope_id,
                artifact_id=command.artifact_id,
                artifact_type=command.artifact_type,
                version=command.artifact_version,
                version_id=command.artifact_version_id,
                content_hash=command.content_hash,
                schema_version=command.schema_version,
            )
        else:
            if proposal is None and command.proposal_hash is not None:
                raise InvalidApprovalRequestError("PR proposal hash requires a PR proposal")
            if any(
                item is not None
                for item in (
                    command.scope_id,
                    command.artifact_id,
                    command.artifact_type,
                    command.artifact_version,
                    command.artifact_version_id,
                    command.content_hash,
                    command.schema_version,
                )
            ):
                raise InvalidApprovalRequestError("PR gate approval request must not include artifact reference")
        request = ApprovalRequest(
            id=self._ids.new_uuid(),
            workflow_run_id=command.workflow_run_id,
            workflow_step_id=command.workflow_step_id,
            workflow_step_name=command.workflow_step_name,
            gate_type=command.gate_type,
            status=ApprovalStatus.PENDING,
            target=target,
            requested_by=command.requested_by,
            policy_version=command.policy_version,
            idempotency_key=command.idempotency_key,
            correlation_id=command.correlation_id,
            created_at=now,
            proposal=proposal,
        )
        return ApprovalRequest(
            id=request.id,
            workflow_run_id=request.workflow_run_id,
            workflow_step_id=request.workflow_step_id,
            workflow_step_name=request.workflow_step_name,
            gate_type=request.gate_type,
            status=request.status,
            target=request.target,
            requested_by=request.requested_by,
            policy_version=request.policy_version,
            idempotency_key=request.idempotency_key,
            correlation_id=request.correlation_id,
            created_at=request.created_at,
            decided_at=request.decided_at,
            request_hash=_request_hash(request),
            proposal=request.proposal,
        )

    def _resolve_principal(self, operator_id: str) -> OperatorPrincipal:
        try:
            principal = self._identity_provider.resolve(operator_id)
        except Exception as exc:
            raise IdentityProviderUnavailableError("identity provider unavailable") from exc
        if principal is None:
            raise OperatorNotFoundError(f"unknown operator identity {operator_id!r}")
        if principal.operator_id != operator_id:
            raise IdentityProviderUnavailableError("identity provider returned a mismatched identity")
        return principal

    def _require_read(self, operator_id: str) -> OperatorPrincipal:
        principal = self._resolve_principal(operator_id)
        if not principal.can_read():
            raise UnauthorizedOperatorError(f"operator {operator_id!r} is not authorized to read approvals")
        return principal

    def _inspect_artifact(self, target: ArtifactTarget) -> ArtifactTargetValidity:
        try:
            return self._artifact_status.inspect(target)
        except ArtifactStatusUnavailableError:
            raise
        except Exception as exc:
            raise ArtifactStatusUnavailableError("artifact status unavailable") from exc

    def _requested_event(self, request: ApprovalRequest) -> ApprovalOutboxEvent:
        return ApprovalOutboxEvent(
            id=self._ids.new_uuid(),
            aggregate_type="approval_request",
            aggregate_id=request.id,
            event_type="ApprovalRequested",
            schema_version="1",
            payload=self._base_payload(request),
            occurred_at=request.created_at,
        )

    def _decision_event(self, *, request: ApprovalRequest, decision: ApprovalDecision) -> ApprovalOutboxEvent:
        event_type = "ApprovalGranted" if decision.decision is DecisionOutcome.APPROVED else "ApprovalRejected"
        payload = self._base_payload(request)
        payload.update(
            {
                "status": decision.decision.value,
                "decision": decision.decision.value,
                "approverRef": decision.operator_id,
                "approverRoles": list(decision.operator_roles),
                "comment": decision.comment,
                "reason": decision.comment or "rejected by operator"
                if decision.decision is DecisionOutcome.REJECTED
                else None,
                "decidedAt": decision.decided_at.isoformat(),
                "decisionId": str(decision.id),
            }
        )
        return ApprovalOutboxEvent(
            id=self._ids.new_uuid(),
            aggregate_type="approval_request",
            aggregate_id=request.id,
            event_type=event_type,
            schema_version="1",
            payload=payload,
            occurred_at=decision.decided_at,
        )

    @staticmethod
    def _base_payload(request: ApprovalRequest) -> dict[str, Any]:
        target: dict[str, Any] = {
            "type": request.target_type.value,
            "gateKey": request.gate_type.value,
            "workflowRunId": str(request.workflow_run_id),
        }
        if request.target is not None:
            target["scopeId"] = str(request.target.scope_id)
            target["artifactRef"] = {
                "artifact_id": str(request.target.artifact_id),
                "version": request.target.version,
                "content_hash": request.target.content_hash,
                "schema_version": request.target.schema_version,
            }
            target["artifactVersionId"] = str(request.target.version_id)
            target["artifactType"] = request.target.artifact_type
        return {
            "requestId": str(request.id),
            "target": target,
            "status": request.status.value,
            "gateType": request.gate_type.value,
            "workflowRunId": str(request.workflow_run_id),
            "workflowStepName": request.workflow_step_name,
            "policyVersion": request.policy_version,
            "correlationId": request.correlation_id,
            "idempotencyKey": f"approval:{request.id}",
        }
