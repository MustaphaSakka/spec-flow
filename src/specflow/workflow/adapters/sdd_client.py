from __future__ import annotations

from uuid import UUID

from ...specification.application.contracts.commands import CallerModel as SddCallerModel
from ...specification.application.contracts.commands import CreateScopeCommand
from ...specification.application.engine import SpecificationEngine
from ...specification.application.errors import (
    NotFoundError as SddNotFoundError,
)
from ...specification.application.errors import (
    RuleSetUnavailableError,
    VersionConflictError,
)
from ...specification.domain.value_objects import ActorKind
from ..application.errors import SddReferenceNotFoundError, SddUnavailableError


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
