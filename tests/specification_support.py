from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from specflow.shared.ids import Uuid4Generator
from specflow.specification.adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from specflow.specification.adapters.outbound.content.filesystem_store import FileSystemContentStore
from specflow.specification.adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from specflow.specification.application.audit import GENESIS_AUDIT_HASH, compute_audit_entry_hash
from specflow.specification.application.dto import (
    AuditEntry,
    OutboxEvent,
    StoredCommand,
)
from specflow.specification.application.engine import SpecificationEngine
from specflow.specification.application.errors import VersionConflictError
from specflow.specification.application.ports.outbound import SemanticAnalysisPort
from specflow.specification.domain.artifacts import Artifact, SpecificationScope
from specflow.specification.domain.configurations import ArtifactProfile, ArtifactTypeDefinition, ValidationRuleSet
from specflow.specification.domain.traceability import ExternalReference, TraceLink
from specflow.specification.domain.validation import ValidationReport
from specflow.specification.domain.value_objects import (
    ActorKind,
    ArtifactId,
    ArtifactType,
    ArtifactVersionId,
    ExternalReferenceId,
    ExternalReferenceKind,
    ScopeId,
    TraceElementKind,
    TraceLinkId,
    ValidationReportId,
)
from support import FixedClock

DEFAULT_SCOPE_ID = UUID("10000000-0000-0000-0000-000000000001")


@dataclass
class FakeSpecState:
    scopes: dict[UUID, SpecificationScope] = field(default_factory=dict)
    artifacts: dict[UUID, Artifact] = field(default_factory=dict)
    type_definitions: dict[tuple[str, int], ArtifactTypeDefinition] = field(default_factory=dict)
    profiles: dict[tuple[str, int], ArtifactProfile] = field(default_factory=dict)
    rule_sets: dict[tuple[str, int], ValidationRuleSet] = field(default_factory=dict)
    reports: dict[UUID, ValidationReport] = field(default_factory=dict)
    external_refs_by_id: dict[UUID, ExternalReference] = field(default_factory=dict)
    external_refs_by_key: dict[tuple[UUID, str, str, str], ExternalReference] = field(default_factory=dict)
    trace_links: dict[UUID, TraceLink] = field(default_factory=dict)
    trace_elements: dict[UUID, list[tuple[TraceElementKind, str]]] = field(default_factory=dict)
    commands: dict[str, StoredCommand] = field(default_factory=dict)
    events: list[OutboxEvent] = field(default_factory=list)
    audit: list[AuditEntry] = field(default_factory=list)


class FakeSpecFactory:
    def __init__(self) -> None:
        self.state = FakeSpecState()
        self.fail_on_append_event = False
        self.fail_on_save_artifact = False
        self.created: list[FakeSpecUnitOfWork] = []

    def create(self) -> FakeSpecUnitOfWork:
        uow = FakeSpecUnitOfWork(self)
        self.created.append(uow)
        return uow


class FakeSpecUnitOfWork:
    def __init__(self, factory: FakeSpecFactory) -> None:
        self._factory = factory
        self._state = FakeSpecState()
        self.started = False
        self.committed = False
        self.rolled_back = False

    def begin(self) -> None:
        self._state = copy.deepcopy(self._factory.state)
        self.started = True

    def commit(self) -> None:
        self._factory.state = copy.deepcopy(self._state)
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True
        self._state = FakeSpecState()

    def _ensure(self) -> FakeSpecState:
        if not self.started:
            raise RuntimeError("unit of work not begun")
        return self._state

    # Scopes
    def get_scope(self, scope_id: ScopeId) -> SpecificationScope | None:
        scope = self._ensure().scopes.get(scope_id.value)
        return copy.deepcopy(scope) if scope is not None else None

    def find_scope(self, project_key: str, change_key: str) -> SpecificationScope | None:
        for scope in self._ensure().scopes.values():
            if scope.project_key == project_key and scope.change_key == change_key:
                return copy.deepcopy(scope)
        return None

    def save_scope(self, scope: SpecificationScope, *, created: bool) -> None:
        state = self._ensure()
        if created and scope.id.value in state.scopes:
            raise VersionConflictError("scope already exists")
        state.scopes[scope.id.value] = copy.deepcopy(scope)

    # Config
    def get_type_definition(self, artifact_type: ArtifactType, schema_version: Any) -> ArtifactTypeDefinition | None:
        state = self._ensure()
        version = schema_version.value if hasattr(schema_version, "value") else int(schema_version)
        return state.type_definitions.get((artifact_type.value, version))

    def save_type_definition(self, definition: ArtifactTypeDefinition) -> None:
        key = (definition.artifact_type.value, definition.schema_version.value)
        self._ensure().type_definitions.setdefault(key, copy.deepcopy(definition))

    def get_profile(self, profile_key: str, version: int) -> ArtifactProfile | None:
        return self._ensure().profiles.get((profile_key, version))

    def save_profile(self, profile: ArtifactProfile) -> None:
        self._ensure().profiles.setdefault((profile.profile_key, profile.version), copy.deepcopy(profile))

    def get_rule_set(self, rule_set_key: str, version: int) -> ValidationRuleSet | None:
        return self._ensure().rule_sets.get((rule_set_key, version))

    def save_rule_set(self, rule_set: ValidationRuleSet) -> None:
        self._ensure().rule_sets.setdefault((rule_set.rule_set_key, rule_set.version), copy.deepcopy(rule_set))

    # Artifacts
    def get_artifact(self, artifact_id: ArtifactId) -> Artifact | None:
        artifact = self._ensure().artifacts.get(artifact_id.value)
        return copy.deepcopy(artifact) if artifact is not None else None

    def save_artifact(self, artifact: Artifact, *, expected_revision: int | None) -> None:
        if self._factory.fail_on_save_artifact:
            raise RuntimeError("simulated save failure")
        state = self._ensure()
        existing = state.artifacts.get(artifact.id.value)
        if expected_revision is None:
            if existing is not None:
                raise VersionConflictError("artifact already exists")
        else:
            if existing is None or existing.revision != expected_revision:
                raise VersionConflictError("artifact was modified concurrently")
        state.artifacts[artifact.id.value] = copy.deepcopy(artifact)

    def list_artifacts_by_scope(self, scope_id: ScopeId) -> list[Artifact]:
        return [copy.deepcopy(item) for item in self._ensure().artifacts.values() if item.scope_id == scope_id]

    def save_trace_elements(
        self, artifact_version_id: ArtifactVersionId, elements: list[tuple[TraceElementKind, str]]
    ) -> None:
        self._ensure().trace_elements[artifact_version_id.value] = list(elements)

    def list_trace_elements(self, artifact_version_id: ArtifactVersionId) -> list[tuple[TraceElementKind, str]]:
        return list(self._ensure().trace_elements.get(artifact_version_id.value, []))

    # Validation
    def save_validation_report(self, report: ValidationReport) -> None:
        self._ensure().reports[report.id.value] = copy.deepcopy(report)

    def get_validation_report(self, report_id: ValidationReportId) -> ValidationReport | None:
        report = self._ensure().reports.get(report_id.value)
        return copy.deepcopy(report) if report is not None else None

    # External refs
    def find_external_reference(
        self, scope_id: ScopeId, kind: Any, external_id: str, external_version: str
    ) -> ExternalReference | None:
        kind_value = kind.value if isinstance(kind, ExternalReferenceKind) else str(kind)
        return self._ensure().external_refs_by_key.get((scope_id.value, kind_value, external_id, external_version))

    def get_external_reference(self, external_reference_id: ExternalReferenceId) -> ExternalReference | None:
        reference = self._ensure().external_refs_by_id.get(external_reference_id.value)
        return copy.deepcopy(reference) if reference is not None else None

    def save_external_reference(self, reference: ExternalReference) -> None:
        state = self._ensure()
        stored = copy.deepcopy(reference)
        state.external_refs_by_id[reference.id.value] = stored
        state.external_refs_by_key[
            (
                reference.scope_id.value,
                reference.ref.kind.value,
                reference.ref.external_id,
                reference.ref.external_version,
            )
        ] = stored

    # Trace links
    def get_trace_link(self, link_id: TraceLinkId) -> TraceLink | None:
        link = self._ensure().trace_links.get(link_id.value)
        return copy.deepcopy(link) if link is not None else None

    def find_trace_link_by_idempotency(self, scope_id: ScopeId, idempotency_key: str) -> TraceLink | None:
        for link in self._ensure().trace_links.values():
            if link.scope_id == scope_id and link.idempotency_key == idempotency_key:
                return copy.deepcopy(link)
        return None

    def list_trace_links_by_scope(self, scope_id: ScopeId) -> list[TraceLink]:
        return [copy.deepcopy(link) for link in self._ensure().trace_links.values() if link.scope_id == scope_id]

    def save_trace_link(self, link: TraceLink) -> None:
        self._ensure().trace_links[link.id.value] = copy.deepcopy(link)

    # Commands / events / audit
    def get_command(self, idempotency_key: str) -> StoredCommand | None:
        return self._ensure().commands.get(idempotency_key)

    def save_command(self, command: StoredCommand) -> None:
        self._ensure().commands[command.idempotency_key] = copy.deepcopy(command)

    def append_event(self, event: OutboxEvent) -> None:
        if self._factory.fail_on_append_event:
            raise RuntimeError("simulated outbox failure")
        self._ensure().events.append(copy.deepcopy(event))

    def list_events(self) -> list[OutboxEvent]:
        return list(self._ensure().events)

    def append_audit(
        self,
        *,
        occurred_at: datetime,
        actor_id: str,
        action: str,
        subject: str,
        outcome: str,
        details: dict[str, Any],
    ) -> AuditEntry:
        state = self._ensure()
        previous_hash = state.audit[-1].entry_hash if state.audit else GENESIS_AUDIT_HASH
        entry_hash = compute_audit_entry_hash(
            previous_hash=previous_hash,
            occurred_at=occurred_at,
            actor_id=actor_id,
            action=action,
            subject=subject,
            outcome=outcome,
            details=details,
        )
        entry = AuditEntry(
            sequence=len(state.audit) + 1,
            id=Uuid4Generator().new_uuid(),
            occurred_at=occurred_at,
            actor_id=actor_id,
            action=action,
            subject=subject,
            outcome=outcome,
            details=copy.deepcopy(details),
            previous_hash=previous_hash,
            entry_hash=entry_hash,
        )
        state.audit.append(entry)
        return entry

    def list_audit_entries(self) -> list[AuditEntry]:
        return list(self._ensure().audit)


@dataclass
class EngineHarness:
    engine: SpecificationEngine
    factory: FakeSpecFactory
    gateway: InMemoryApprovalGateway
    content_store: FileSystemContentStore
    clock: FixedClock


def make_engine_harness(
    tmp_path: Path,
    *,
    semantic_analysis: SemanticAnalysisPort | None = None,
    seed: bool = True,
) -> EngineHarness:
    factory = FakeSpecFactory()
    gateway = InMemoryApprovalGateway()
    content_store = FileSystemContentStore(tmp_path / "content")
    clock = FixedClock()
    engine = SpecificationEngine(
        uow_factory=factory,
        content_store=content_store,
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=gateway,
        semantic_analysis=semantic_analysis,
        clock=clock,
        id_generator=Uuid4Generator(),
    )
    if seed:
        engine.seed_builtin_configuration()
    return EngineHarness(engine=engine, factory=factory, gateway=gateway, content_store=content_store, clock=clock)


def caller_model(
    role: str = "specification_agent", *, kind: ActorKind = ActorKind.AGENT, actor_id: str | None = None
) -> Any:
    from specflow.specification.application.contracts.commands import CallerModel

    if kind is ActorKind.AGENT:
        return CallerModel(
            kind=kind,
            role=role,
            actor_id=actor_id or f"{role}-1",
            agent_version="1.0.0",
            invocation_id="invocation-1",
            prompt_version="prompt-v1",
            model="test-model",
        )
    return CallerModel(kind=kind, role=role, actor_id=actor_id or role)


def admin_caller() -> Any:
    return caller_model("maintainer", kind=ActorKind.HUMAN)


def system_caller() -> Any:
    return caller_model("system", kind=ActorKind.SYSTEM)


def human_caller(role: str = "human") -> Any:
    return caller_model(role, kind=ActorKind.HUMAN)


def prd_content() -> dict[str, Any]:
    return {
        "problem": "The widget is hard to use",
        "goals": ["Make the widget usable"],
        "nonGoals": ["Rebuild the platform"],
        "actors": ["Developer"],
        "useCases": ["Configure widget"],
        "constraints": ["Stay offline"],
        "assumptions": ["Python available"],
        "openQuestions": [],
        "scopeReference": "demo-scope",
    }


def acceptance_criterion(ac_id: str = "AC-001-1") -> dict[str, Any]:
    return {"id": ac_id, "given": "a widget", "when": "it is configured", "then": "it works"}


def requirement(req_id: str = "REQ-001", ac_id: str | None = None) -> dict[str, Any]:
    return {
        "id": req_id,
        "statement": "The system shall configure the widget",
        "acceptanceCriteria": [acceptance_criterion(ac_id or f"AC-{req_id.split('-')[-1]}-1")],
    }


def functional_content(requirements: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "requirements": requirements if requirements is not None else [requirement()],
        "edgeCases": ["Empty configuration"],
        "outOfScope": ["Cloud sync"],
        "questions": [],
        "sources": [],
    }


def technical_content() -> dict[str, Any]:
    return {
        "designOverview": "Use a repository and ports",
        "interfaces": [{"name": "WidgetService", "description": "Configures widget"}],
        "dataModel": "Widget config stored in PostgreSQL",
        "constraints": ["No external network"],
        "testStrategy": "Unit and integration tests",
        "securityConsiderations": "Validate inputs",
        "knownRisks": ["Migration risk"],
        "references": [],
    }


def architecture_content(decisions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "context": "Existing monolith",
        "decisions": decisions
        if decisions is not None
        else [
            {
                "id": "DECISION-001",
                "title": "Use hexagonal architecture",
                "context": "Need isolation",
                "decision": "Ports and adapters",
                "alternatives": ["Layered monolith"],
                "consequences": "More interfaces",
            }
        ],
        "componentImpacts": ["specification"],
        "risks": ["Scope creep"],
        "references": [],
    }


def plan_content() -> dict[str, Any]:
    return {
        "summary": "Implement widget configuration",
        "steps": ["Create domain", "Expose service"],
        "ordering": ["step-1", "step-2"],
        "verificationStrategy": "Unit tests",
        "risks": ["Time"],
        "requirementCoverage": [{"requirement": "REQ-001", "tasks": ["TASK-001"]}],
        "references": [],
    }


def task_content(
    task_key: str = "TASK-001",
    *,
    kind: str = "feature",
    requirement_refs: list[str] | None = None,
    chore_justification: str | None = None,
) -> dict[str, Any]:
    content: dict[str, Any] = {
        "taskKey": task_key,
        "title": "Implement widget service",
        "description": "Add the widget service",
        "kind": kind,
        "dependsOn": [],
        "verificationCriteria": ["Tests pass"],
        "expectedTouches": ["src/widget.py"],
        "requirementRefs": requirement_refs if requirement_refs is not None else ["REQ-001"],
    }
    if chore_justification is not None:
        content["choreJustification"] = chore_justification
    return content


def validation_report_content() -> dict[str, Any]:
    return {
        "targetRef": {
            "artifact_id": str(UUID(int=1)),
            "version": 1,
            "content_hash": "sha256:" + "0" * 64,
            "schema_version": 1,
        },
        "outcome": "PASSED",
        "engineVersion": "m2-sdd-engine-v1",
        "summary": "All validations passed",
    }


__all__ = [
    "DEFAULT_SCOPE_ID",
    "EngineHarness",
    "FakeSpecFactory",
    "FakeSpecState",
    "FakeSpecUnitOfWork",
    "acceptance_criterion",
    "admin_caller",
    "architecture_content",
    "caller_model",
    "functional_content",
    "human_caller",
    "make_engine_harness",
    "plan_content",
    "prd_content",
    "requirement",
    "system_caller",
    "task_content",
    "technical_content",
    "validation_report_content",
]
