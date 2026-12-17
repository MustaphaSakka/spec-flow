from __future__ import annotations

from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ...domain.value_objects import (
    Actor,
    ActorKind,
    ArtifactRef,
    ArtifactType,
    ContentHash,
    ElementKey,
    ExternalReferenceId,
    ExternalReferenceKind,
    SchemaVersion,
    TraceElementKind,
    TraceNodeRef,
    TraceNodeType,
    TraceRelation,
)


class _CommandModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class CallerModel(_CommandModel):
    kind: ActorKind
    role: str = Field(min_length=1, max_length=100)
    actor_id: str = Field(min_length=1, max_length=128)
    agent_version: str | None = Field(default=None, min_length=1, max_length=64)
    invocation_id: str | None = Field(default=None, min_length=1, max_length=128)
    prompt_version: str | None = Field(default=None, min_length=1, max_length=128)
    model: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _agent_fields(self) -> CallerModel:
        if self.kind is ActorKind.AGENT and (not self.agent_version or not self.invocation_id):
            raise ValueError("agent callers require agent_version and invocation_id")
        return self

    def to_domain(self) -> Actor:
        return Actor(
            kind=self.kind,
            role=self.role,
            actor_id=self.actor_id,
            agent_version=self.agent_version,
            invocation_id=self.invocation_id,
            prompt_version=self.prompt_version,
            model=self.model,
        )


class ArtifactRefModel(_CommandModel):
    artifact_id: UUID
    version: int = Field(gt=0)
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    schema_version: int = Field(gt=0)

    def to_domain(self) -> ArtifactRef:
        from ...domain.value_objects import ArtifactId

        return ArtifactRef(
            artifact_id=ArtifactId(self.artifact_id),
            version=self.version,
            content_hash=ContentHash(self.content_hash),
            schema_version=SchemaVersion(self.schema_version),
        )

    @classmethod
    def from_domain(cls, ref: ArtifactRef) -> ArtifactRefModel:
        return cls(
            artifact_id=ref.artifact_id.value,
            version=ref.version,
            content_hash=ref.content_hash.value,
            schema_version=ref.schema_version.value,
        )


class TraceNodeModel(_CommandModel):
    node_type: TraceNodeType
    artifact_ref: ArtifactRefModel | None = None
    element_kind: TraceElementKind | None = None
    element_key: str | None = None
    external_reference_id: UUID | None = None

    def to_domain(self) -> TraceNodeRef:
        return TraceNodeRef(
            node_type=self.node_type,
            artifact_ref=self.artifact_ref.to_domain() if self.artifact_ref is not None else None,
            element_kind=self.element_kind,
            element_key=ElementKey(self.element_key) if self.element_key is not None else None,
            external_reference_id=ExternalReferenceId(self.external_reference_id)
            if self.external_reference_id is not None
            else None,
        )


class CreateScopeCommand(_CommandModel):
    scope_id: UUID
    project_key: str = Field(min_length=1, max_length=128)
    change_key: str = Field(min_length=1, max_length=128)
    profile_key: str = Field(min_length=1, max_length=128)
    profile_version: int = Field(gt=0)
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)


class ProposeArtifactVersionCommand(_CommandModel):
    scope_id: UUID
    artifact_type: ArtifactType
    schema_version: int = Field(gt=0)
    content: dict[str, Any]
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
    artifact_id: UUID | None = None
    expected_version: int | None = Field(default=None, ge=0)
    upstream_refs: list[ArtifactRefModel] = Field(default_factory=list)


class SubmitForValidationCommand(_CommandModel):
    artifact_id: UUID
    version_id: UUID
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=0)


class RequestArtifactApprovalCommand(_CommandModel):
    artifact_id: UUID
    version_id: UUID
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=0)


class ApplyApprovalDecisionCommand(_CommandModel):
    approval_ref: str = Field(min_length=1, max_length=128)
    artifact_id: UUID
    version_id: UUID
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=0)


class RevokeApprovalCommand(_CommandModel):
    artifact_id: UUID
    version_id: UUID
    caller: CallerModel
    reason: str = Field(min_length=1, max_length=500)
    idempotency_key: str = Field(min_length=1, max_length=128)
    expected_version: int | None = Field(default=None, ge=0)


class RecordExternalReferenceCommand(_CommandModel):
    scope_id: UUID
    kind: ExternalReferenceKind
    external_id: str = Field(min_length=1, max_length=200)
    external_version: str = Field(min_length=1, max_length=200)
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_context: str = Field(min_length=1, max_length=100)
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)


class AddTraceLinkCommand(_CommandModel):
    scope_id: UUID
    from_node: TraceNodeModel
    to_node: TraceNodeModel
    relation: TraceRelation
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)


class RetractTraceLinkCommand(_CommandModel):
    link_id: UUID
    reason: str = Field(min_length=1, max_length=500)
    caller: CallerModel
    idempotency_key: str = Field(min_length=1, max_length=128)
