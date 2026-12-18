from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine

from ..event_delivery.adapters.persistence.inbox_store import SqlAlchemyInboxParticipant
from ..event_delivery.application.contracts import (
    InboxMessage,
    LeaseContext,
    LeaseLostError,
    PermanentMessageError,
    TransientMessageError,
)
from ..event_delivery.application.observability import DeliveryLogger, DeliveryMetrics
from ..shared.clock import Clock
from ..specification.application.contracts.commands import (
    ApplyApprovalDecisionCommand,
    CallerModel,
)
from ..specification.application.engine import SpecificationEngine
from ..specification.application.errors import (
    ApplicationError,
    ApprovalMismatchError,
    VersionConflictError,
)
from ..specification.application.errors import NotFoundError as SddNotFoundError
from ..specification.application.errors import UnauthorizedActorError as SddUnauthorizedActorError
from ..specification.domain.errors import InvalidTransitionError as SddInvalidTransitionError
from ..specification.domain.errors import SpecificationError
from ..specification.domain.value_objects import ActorKind


class _ArtifactRefPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    artifact_id: UUID
    version: int = Field(gt=0)
    content_hash: str
    schema_version: int = Field(gt=0)


class _ApprovalTargetPayload(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    type: Literal["ARTIFACT", "WORKFLOW_GATE"]
    artifact_ref: _ArtifactRefPayload | None = Field(default=None, alias="artifactRef")
    scope_id: UUID | None = Field(default=None, alias="scopeId")
    workflow_run_id: UUID | None = Field(default=None, alias="workflowRunId")
    gate_key: str | None = Field(default=None, alias="gateKey")
    artifact_version_id: UUID | None = Field(default=None, alias="artifactVersionId")


class _ApprovalEventPayload(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    request_id: str = Field(alias="requestId", min_length=1, max_length=128)
    target: _ApprovalTargetPayload


class ApprovalBridgeHandler:
    """Pont SDD : consomme les décisions Human Approval ciblant un ARTEFACT et applique M2.

    Aucun accès direct à la persistance M2 : le pont utilise les commandes applicatives publiées
    `ApplyApprovalDecision` (acteur SYSTEM) et une clé d'idempotence dérivée de l'événement.
    """

    def __init__(
        self,
        *,
        engine: Engine,
        specification_engine: SpecificationEngine,
        clock: Clock,
        logger: DeliveryLogger,
        metrics: DeliveryMetrics,
    ) -> None:
        self._engine = engine
        self._specification_engine = specification_engine
        self._clock = clock
        self._logger = logger
        self._metrics = metrics

    def handle(self, message: InboxMessage, lease: LeaseContext) -> None:
        if message.envelope.source_module != "human_approval":
            raise PermanentMessageError("unsupported_source_module")
        if message.envelope.event_type not in ("ApprovalGranted", "ApprovalRejected"):
            self._mark_processed(message, lease)
            return
        try:
            payload = _ApprovalEventPayload.model_validate(message.envelope.payload)
        except ValidationError as exc:
            raise PermanentMessageError("invalid_payload") from exc
        if payload.target.type != "ARTIFACT":
            self._mark_processed(message, lease)
            return
        artifact_ref = payload.target.artifact_ref
        if artifact_ref is None:
            raise PermanentMessageError("missing_artifact_ref")
        version_id = payload.target.artifact_version_id or self._resolve_version_id(payload.target)
        command = ApplyApprovalDecisionCommand(
            approval_ref=payload.request_id,
            artifact_id=artifact_ref.artifact_id,
            version_id=version_id,
            caller=CallerModel(
                kind=ActorKind.SYSTEM,
                role="system",
                actor_id="specification.approval_bridge",
            ),
            idempotency_key=f"approval-bridge:{message.envelope.event_id}",
        )
        try:
            result = self._specification_engine.apply_approval_decision(command)
        except SddNotFoundError as exc:
            raise PermanentMessageError("artifact_or_version_not_found") from exc
        except VersionConflictError as exc:
            raise TransientMessageError("m2_version_conflict") from exc
        except (
            ApprovalMismatchError,
            SddInvalidTransitionError,
            SddUnauthorizedActorError,
            ApplicationError,
            SpecificationError,
        ) as exc:
            raise PermanentMessageError(f"m2_approval_application_rejected:{type(exc).__name__}") from exc
        if result.outcome == "PENDING":
            raise PermanentMessageError("approval_decision_missing_in_gateway")
        self._mark_processed(message, lease)
        self._metrics.increment("approval_bridge_processed_total")
        self._logger.info(
            "approval_bridge_applied",
            request_id=payload.request_id,
            event_type=message.envelope.event_type,
            workflow_run_id=str(payload.target.workflow_run_id) if payload.target.workflow_run_id else None,
            scope_id=str(payload.target.scope_id) if payload.target.scope_id else None,
            artifact_id=str(artifact_ref.artifact_id),
            outcome=result.outcome,
            correlation_id=message.envelope.correlation_id,
        )

    def _resolve_version_id(self, target: _ApprovalTargetPayload) -> UUID:
        artifact_ref = target.artifact_ref
        if artifact_ref is None:
            raise PermanentMessageError("missing_artifact_ref")
        try:
            view = self._specification_engine.get_artifact(artifact_ref.artifact_id)
        except SddNotFoundError as exc:
            raise PermanentMessageError("artifact_not_found") from exc
        matching = next(
            (
                version
                for version in view.versions
                if version.version_number == artifact_ref.version
                and version.content_hash == artifact_ref.content_hash
                and version.schema_version == artifact_ref.schema_version
            ),
            None,
        )
        if matching is None:
            raise PermanentMessageError("artifact_version_not_found")
        return matching.version_id

    def _mark_processed(self, message: InboxMessage, lease: LeaseContext) -> None:
        with self._engine.begin() as connection:
            participant = SqlAlchemyInboxParticipant(connection)
            if not participant.mark_processed(message.id, lease.owner, lease.epoch, self._clock.now()):
                raise LeaseLostError("inbox lease was lost before confirmation")
