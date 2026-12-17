from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol

from ...domain.artifacts import Artifact, SpecificationScope
from ...domain.configurations import ArtifactProfile, ArtifactTypeDefinition, ValidationRuleSet
from ...domain.traceability import ExternalReference, TraceLink
from ...domain.validation import SemanticAdvisory, ValidationReport
from ...domain.value_objects import (
    ArtifactId,
    ArtifactType,
    ArtifactVersionId,
    ExternalReferenceId,
    SchemaVersion,
    ScopeId,
    TraceElementKind,
    TraceLinkId,
    ValidationReportId,
)
from ..dto import (
    ApprovalDecisionData,
    ApprovalRequestData,
    AuditEntry,
    OutboxEvent,
    SemanticAnalysisRequest,
    StoredCommand,
)


class ContentStorePort(Protocol):
    """Stockage de contenus immuables adressé par hash."""

    def store(self, content_hash: str, canonical_bytes: bytes) -> str: ...

    def load(self, content_ref: str) -> bytes: ...

    def delete(self, content_ref: str) -> None: ...

    def list_refs(self) -> list[str]: ...

    def gc_orphans(self, referenced_refs: set[str]) -> int: ...


class SchemaValidatorPort(Protocol):
    """Validation JSON Schema 2020-12 d'un contenu."""

    def validate(self, schema: dict[str, Any], content: dict[str, Any]) -> list[str]: ...


class ApprovalGateway(Protocol):
    """Port vers Human Approval (M2 : fake/in-memory en attendant M3+)."""

    def request_approval(self, request: ApprovalRequestData) -> str: ...

    def get_decision(self, approval_ref: str) -> ApprovalDecisionData | None: ...


class SemanticAnalysisPort(Protocol):
    """Analyse sémantique consultative (jamais décisionnaire seule)."""

    def analyze(self, request: SemanticAnalysisRequest) -> SemanticAdvisory: ...


class SpecificationUnitOfWork(Protocol):
    """Unité de travail PostgreSQL du moteur SDD (un schéma, une transaction)."""

    def begin(self) -> None: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...

    # Scopes
    def get_scope(self, scope_id: ScopeId) -> SpecificationScope | None: ...
    def find_scope(self, project_key: str, change_key: str) -> SpecificationScope | None: ...
    def save_scope(self, scope: SpecificationScope, *, created: bool) -> None: ...

    # Configuration versionnée
    def get_type_definition(
        self, artifact_type: ArtifactType, schema_version: SchemaVersion
    ) -> ArtifactTypeDefinition | None: ...
    def save_type_definition(self, definition: ArtifactTypeDefinition) -> None: ...
    def get_profile(self, profile_key: str, version: int) -> ArtifactProfile | None: ...
    def save_profile(self, profile: ArtifactProfile) -> None: ...
    def get_rule_set(self, rule_set_key: str, version: int) -> ValidationRuleSet | None: ...
    def save_rule_set(self, rule_set: ValidationRuleSet) -> None: ...

    # Artefacts et éléments
    def get_artifact(self, artifact_id: ArtifactId) -> Artifact | None: ...
    def save_artifact(self, artifact: Artifact, *, expected_revision: int | None) -> None: ...
    def list_artifacts_by_scope(self, scope_id: ScopeId) -> list[Artifact]: ...
    def save_trace_elements(
        self, artifact_version_id: ArtifactVersionId, elements: Sequence[tuple[TraceElementKind, str]]
    ) -> None: ...
    def list_trace_elements(self, artifact_version_id: ArtifactVersionId) -> list[tuple[TraceElementKind, str]]: ...

    # Validation
    def save_validation_report(self, report: ValidationReport) -> None: ...
    def get_validation_report(self, report_id: ValidationReportId) -> ValidationReport | None: ...

    # Références externes
    def find_external_reference(
        self, scope_id: ScopeId, kind: Any, external_id: str, external_version: str
    ) -> ExternalReference | None: ...
    def get_external_reference(self, external_reference_id: ExternalReferenceId) -> ExternalReference | None: ...
    def save_external_reference(self, reference: ExternalReference) -> None: ...

    # Liens de traçabilité
    def get_trace_link(self, link_id: TraceLinkId) -> TraceLink | None: ...
    def find_trace_link_by_idempotency(self, scope_id: ScopeId, idempotency_key: str) -> TraceLink | None: ...
    def list_trace_links_by_scope(self, scope_id: ScopeId) -> list[TraceLink]: ...
    def save_trace_link(self, link: TraceLink) -> None: ...

    # Idempotence, outbox, audit
    def get_command(self, idempotency_key: str) -> StoredCommand | None: ...
    def save_command(self, command: StoredCommand) -> None: ...
    def append_event(self, event: OutboxEvent) -> None: ...
    def list_events(self) -> list[OutboxEvent]: ...
    def append_audit(
        self,
        *,
        occurred_at: datetime,
        actor_id: str,
        action: str,
        subject: str,
        outcome: str,
        details: dict[str, Any],
    ) -> AuditEntry: ...
    def list_audit_entries(self) -> list[AuditEntry]: ...


class SpecificationUnitOfWorkFactory(Protocol):
    def create(self) -> SpecificationUnitOfWork: ...


__all__ = [
    "ApprovalGateway",
    "ContentStorePort",
    "SchemaValidatorPort",
    "SemanticAnalysisPort",
    "SpecificationUnitOfWork",
    "SpecificationUnitOfWorkFactory",
]
