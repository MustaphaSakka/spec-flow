from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from ...specification.application.contracts.commands import (
    ArtifactRefModel,
    CreateScopeCommand,
    ProposeArtifactVersionCommand,
    RecordExternalReferenceCommand,
    SubmitForValidationCommand,
)
from ...specification.application.contracts.commands import CallerModel as SddCallerModel
from ...specification.application.engine import SpecificationEngine
from ...specification.application.errors import (
    ApplicationError,
    RuleSetUnavailableError,
    VersionConflictError,
)
from ...specification.application.errors import NotFoundError as SddNotFoundError
from ...specification.domain.errors import SpecificationError
from ...specification.domain.value_objects import ActorKind
from ..application.contracts import (
    ArtifactRefPayload,
    ArtifactSnapshot,
    ProducedArtifactRef,
    ProducedExternalReference,
    ValidationSnapshot,
)
from ..application.errors import (
    SddOperationError,
    SddReferenceNotFoundError,
    SddUnavailableError,
)


class SpecificationEngineSddPort:
    """Adaptateur du port SddPort vers le moteur applicatif M2 (sans accès direct à sa persistance)."""

    def __init__(self, engine: SpecificationEngine, *, actor_id: str = "workflow_orchestrator") -> None:
        self._engine = engine
        self._caller = SddCallerModel(kind=ActorKind.SYSTEM, role="system", actor_id=actor_id)

    def create_scope(
        self,
        *,
        scope_id: UUID,
        project_key: str,
        change_key: str,
        profile_key: str,
        profile_version: int,
        idempotency_key: str,
    ) -> UUID:
        command = CreateScopeCommand(
            scope_id=scope_id,
            project_key=project_key,
            change_key=change_key,
            profile_key=profile_key,
            profile_version=profile_version,
            caller=self._caller,
            idempotency_key=idempotency_key,
        )
        try:
            result = self._engine.create_scope(command)
        except (RuleSetUnavailableError, VersionConflictError, SddNotFoundError) as exc:
            raise SddReferenceNotFoundError(f"scope configuration unavailable: {type(exc).__name__}") from exc
        except Exception as exc:
            raise SddUnavailableError(f"specification engine unavailable: {type(exc).__name__}") from exc
        return result.scope_id

    def get_artifact_scope(self, artifact_id: UUID) -> tuple[UUID, str] | None:
        try:
            view = self._engine.get_artifact(artifact_id)
        except SddNotFoundError:
            return None
        except Exception as exc:
            raise SddUnavailableError(f"specification engine unavailable: {type(exc).__name__}") from exc
        return view.scope_id, view.artifact_type

    def list_artifacts(self, scope_id: UUID) -> list[ArtifactSnapshot]:
        try:
            views = self._engine.list_artifacts(scope_id)
        except SddNotFoundError as exc:
            raise SddReferenceNotFoundError("scope not found") from exc
        except Exception as exc:
            raise SddUnavailableError(f"specification engine unavailable: {type(exc).__name__}") from exc
        snapshots: list[ArtifactSnapshot] = []
        for view in views:
            if not view.versions:
                continue
            latest = max(view.versions, key=lambda item: item.version_number)
            snapshots.append(
                ArtifactSnapshot(
                    artifact_id=view.artifact_id,
                    artifact_type=view.artifact_type,
                    version=latest.version_number,
                    version_id=latest.version_id,
                    content_hash=latest.content_hash,
                    schema_version=latest.schema_version,
                    status=latest.status,
                    freshness=latest.freshness,
                    approval_valid=latest.approval_valid,
                    usable=latest.usable,
                    revision=view.revision,
                )
            )
        return snapshots

    def get_artifact_content(self, artifact_id: UUID, version: int) -> dict[str, Any]:
        try:
            content = self._engine.get_artifact_content(artifact_id, version)
        except SddNotFoundError as exc:
            raise SddReferenceNotFoundError("artifact version not found") from exc
        except (ApplicationError, SpecificationError) as exc:
            raise self._map_permanent(exc) from exc
        except Exception as exc:
            raise SddUnavailableError(f"specification engine unavailable: {type(exc).__name__}") from exc
        return dict(content)

    def _agent_caller(
        self,
        role: str,
        actor_id: str,
        invocation_id: str,
        *,
        agent_version: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
    ) -> SddCallerModel:
        return SddCallerModel(
            kind=ActorKind.AGENT,
            role=role,
            actor_id=actor_id,
            agent_version=agent_version or "mvp-sim-1",
            invocation_id=invocation_id,
            prompt_version=prompt_version or "simulated-v1",
            model=model or "simulated",
        )

    def _map_permanent(self, exc: Exception) -> SddOperationError:
        return SddOperationError(f"{type(exc).__name__}: {exc}")

    def propose_artifact_version(
        self,
        *,
        scope_id: UUID,
        artifact_type: str,
        schema_version: int,
        content: dict[str, object],
        caller_role: str,
        caller_actor_id: str,
        invocation_id: str,
        idempotency_key: str,
        artifact_id: UUID | None = None,
        expected_version: int | None = None,
        upstream_refs: Sequence[ArtifactRefPayload] = (),
        agent_version: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
    ) -> ProducedArtifactRef:
        from ...specification.domain.value_objects import ArtifactType

        try:
            artifact_kind = ArtifactType(artifact_type)
        except ValueError as exc:
            raise SddOperationError(f"unknown artifact type: {artifact_type}") from exc
        refs = [
            ArtifactRefModel(
                artifact_id=ref.artifact_id,
                version=ref.version,
                content_hash=ref.content_hash,
                schema_version=ref.schema_version,
            )
            for ref in upstream_refs
        ]
        command = ProposeArtifactVersionCommand(
            scope_id=scope_id,
            artifact_type=artifact_kind,
            schema_version=schema_version,
            content=content,
            caller=self._agent_caller(
                caller_role,
                caller_actor_id,
                invocation_id,
                agent_version=agent_version,
                prompt_version=prompt_version,
                model=model,
            ),
            idempotency_key=idempotency_key,
            artifact_id=artifact_id,
            expected_version=expected_version,
            upstream_refs=refs,
        )
        try:
            result = self._engine.propose_artifact_version(command)
        except (ApplicationError, SpecificationError) as exc:
            raise self._map_permanent(exc) from exc
        except Exception as exc:
            raise SddUnavailableError(f"specification engine unavailable: {type(exc).__name__}") from exc
        return ProducedArtifactRef(
            artifact_id=result.artifact_id,
            artifact_type=artifact_type,
            version_id=result.version_id,
            version=result.version_number,
            content_hash=result.content_hash,
            schema_version=result.schema_version,
            status=result.status,
        )

    def submit_for_validation(
        self,
        *,
        artifact_id: UUID,
        version_id: UUID,
        caller_role: str,
        caller_actor_id: str,
        invocation_id: str,
        idempotency_key: str,
        expected_version: int | None = None,
        agent_version: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
    ) -> ValidationSnapshot:
        command = SubmitForValidationCommand(
            artifact_id=artifact_id,
            version_id=version_id,
            caller=self._agent_caller(
                caller_role,
                caller_actor_id,
                invocation_id,
                agent_version=agent_version,
                prompt_version=prompt_version,
                model=model,
            ),
            idempotency_key=idempotency_key,
            expected_version=expected_version,
        )
        try:
            result = self._engine.submit_for_validation(command)
        except (ApplicationError, SpecificationError) as exc:
            raise self._map_permanent(exc) from exc
        except Exception as exc:
            raise SddUnavailableError(f"specification engine unavailable: {type(exc).__name__}") from exc
        findings = tuple(f"{finding.code}:{finding.message}" for finding in result.findings)
        return ValidationSnapshot(
            outcome=result.outcome,
            promoted=result.promoted,
            report_id=result.report_id,
            findings=findings,
        )

    def record_external_reference(
        self,
        *,
        scope_id: UUID,
        kind: str,
        external_id: str,
        external_version: str,
        content_hash: str,
        source_context: str,
        caller_role: str,
        caller_actor_id: str,
        invocation_id: str,
        idempotency_key: str,
        agent_version: str | None = None,
        prompt_version: str | None = None,
        model: str | None = None,
    ) -> ProducedExternalReference:
        from ...specification.domain.value_objects import ExternalReferenceKind

        try:
            reference_kind = ExternalReferenceKind(kind)
        except ValueError as exc:
            raise SddOperationError(f"unknown external reference kind: {kind}") from exc
        command = RecordExternalReferenceCommand(
            scope_id=scope_id,
            kind=reference_kind,
            external_id=external_id,
            external_version=external_version,
            content_hash=content_hash,
            source_context=source_context,
            caller=self._agent_caller(
                caller_role,
                caller_actor_id,
                invocation_id,
                agent_version=agent_version,
                prompt_version=prompt_version,
                model=model,
            ),
            idempotency_key=idempotency_key,
        )
        try:
            result = self._engine.record_external_reference(command)
        except (ApplicationError, SpecificationError) as exc:
            raise self._map_permanent(exc) from exc
        except Exception as exc:
            raise SddUnavailableError(f"specification engine unavailable: {type(exc).__name__}") from exc
        return ProducedExternalReference(
            external_reference_id=result.external_reference_id,
            kind=result.kind,
            external_id=result.external_id,
            external_version=result.external_version,
            content_hash=result.content_hash,
            source_context=source_context,
        )
