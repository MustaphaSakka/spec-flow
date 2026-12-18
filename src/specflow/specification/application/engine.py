from __future__ import annotations

from hashlib import sha256
from typing import Any
from uuid import UUID

from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ..domain import roles
from ..domain.artifacts import ApprovalBinding, Artifact, ArtifactVersion, SpecificationScope
from ..domain.canonical import (
    canonicalize_content,
    compute_content_hash,
    parse_canonical_json,
)
from ..domain.configurations import ArtifactProfile, ArtifactTypeDefinition, ValidationRuleSet
from ..domain.errors import (
    CanonicalizationError,
    ContentIntegrityError,
    InvalidTraceLinkError,
    InvalidTransitionError,
    InvalidValueError,
)
from ..domain.traceability import (
    ExternalReference,
    TraceLink,
    compute_coverage,
    would_create_cycle,
)
from ..domain.validation import (
    SemanticAdvisory,
    ValidationFinding,
    ValidationReport,
    evaluate_business_rules,
    extract_trace_elements,
)
from ..domain.value_objects import (
    Actor,
    ActorKind,
    ApprovalBindingStatus,
    ApprovalDecisionOutcome,
    ApprovalMode,
    ArtifactId,
    ArtifactRef,
    ArtifactStatus,
    ArtifactType,
    ArtifactVersionId,
    ContentHash,
    ExternalRef,
    ExternalReferenceId,
    FindingSeverity,
    Freshness,
    Provenance,
    SchemaVersion,
    ScopeId,
    TraceElementKind,
    TraceLinkId,
    TraceNodeRef,
    TraceNodeType,
    ValidationOutcome,
    ValidationReportId,
)
from .contracts.commands import (
    AddTraceLinkCommand,
    ApplyApprovalDecisionCommand,
    ArtifactRefModel,
    CreateScopeCommand,
    ProposeArtifactVersionCommand,
    RecordExternalReferenceCommand,
    RequestArtifactApprovalCommand,
    RetractTraceLinkCommand,
    RevokeApprovalCommand,
    SubmitForValidationCommand,
)
from .contracts.results import (
    ApprovalBindingView,
    ApprovalResultModel,
    ArtifactVersionResult,
    ArtifactVersionView,
    ArtifactView,
    ExternalReferenceResult,
    FindingModel,
    ObsolescenceImpactView,
    OrphanTaskView,
    RequirementCoverageView,
    ScopeConformanceView,
    ScopeResult,
    SemanticAdvisoryModel,
    SemanticFindingModel,
    StaleArtifactView,
    TraceabilityMatrixView,
    TraceLinkResult,
    ValidationReportView,
    ValidationResultModel,
)
from .dto import (
    ApprovalDecisionData,
    ApprovalRequestData,
    AuditEntry,
    OutboxEvent,
    SemanticAnalysisRequest,
    StoredCommand,
)
from .errors import (
    ApplicationError,
    ApprovalMismatchError,
    IdempotencyConflictError,
    NotFoundError,
    RuleSetUnavailableError,
    UnauthorizedActorError,
    UnauthorizedProducerError,
    VersionConflictError,
)
from .ports.outbound import (
    ApprovalGateway,
    ContentStorePort,
    SchemaValidatorPort,
    SemanticAnalysisPort,
    SpecificationUnitOfWork,
    SpecificationUnitOfWorkFactory,
)

ENGINE_VERSION = "m2-sdd-engine-v1"
_SCHEMA_EVENT_VERSION = "1"


def _payload_hash(payload: dict[str, Any]) -> str:
    try:
        canonical = canonicalize_content(payload)
    except CanonicalizationError as exc:
        raise CanonicalizationError(str(exc)) from exc
    return "sha256:" + sha256(canonical).hexdigest()


def _ref_to_dict(ref: ArtifactRef) -> dict[str, Any]:
    return {
        "artifact_id": str(ref.artifact_id.value),
        "version": ref.version,
        "content_hash": ref.content_hash.value,
        "schema_version": ref.schema_version.value,
    }


def _ref_from_domain(ref: ArtifactRef) -> ArtifactRefModel:
    return ArtifactRefModel.from_domain(ref)


def _finding_to_model(finding: ValidationFinding) -> FindingModel:
    return FindingModel(
        code=finding.code,
        severity=finding.severity.value,
        path=finding.path,
        message=finding.message,
        blocking=finding.blocking,
    )


def _advisory_to_model(advisory: SemanticAdvisory | None) -> SemanticAdvisoryModel | None:
    if advisory is None:
        return None
    return SemanticAdvisoryModel(
        available=advisory.available,
        findings=[SemanticFindingModel(code=f.code, message=f.message, severity=f.severity) for f in advisory.findings],
        model=advisory.model,
        prompt_version=advisory.prompt_version,
        input_hashes=list(advisory.input_hashes),
        notes=advisory.notes,
    )


class SpecificationEngine:
    """Services applicatifs du Production SDD Engine (M2)."""

    def __init__(
        self,
        *,
        uow_factory: SpecificationUnitOfWorkFactory,
        content_store: ContentStorePort,
        schema_validator: SchemaValidatorPort,
        approval_gateway: ApprovalGateway,
        semantic_analysis: SemanticAnalysisPort | None = None,
        clock: Clock,
        id_generator: IdGenerator,
    ) -> None:
        self._uow_factory = uow_factory
        self._content_store = content_store
        self._schema_validator = schema_validator
        self._approval_gateway = approval_gateway
        self._semantic_analysis = semantic_analysis
        self._clock = clock
        self._ids = id_generator

    # ------------------------------------------------------------------ helpers

    def _cached_result(
        self, uow: SpecificationUnitOfWork, command_type: str, key: str, payload_hash: str
    ) -> dict[str, Any] | None:
        stored = uow.get_command(key)
        if stored is None:
            return None
        if stored.command_type != command_type or stored.payload_hash != payload_hash:
            raise IdempotencyConflictError("idempotency key already used with a different command or payload")
        return stored.result

    @staticmethod
    def _save_command(
        uow: SpecificationUnitOfWork,
        *,
        key: str,
        command_type: str,
        actor_id: str,
        payload_hash: str,
        result: dict[str, Any],
        now: Any,
    ) -> None:
        uow.save_command(
            StoredCommand(
                idempotency_key=key,
                command_type=command_type,
                actor_id=actor_id,
                payload_hash=payload_hash,
                result=result,
                created_at=now,
            )
        )

    def _emit(
        self,
        uow: SpecificationUnitOfWork,
        *,
        aggregate_type: str,
        aggregate_id: UUID,
        event_type: str,
        payload: dict[str, Any],
        now: Any,
    ) -> None:
        uow.append_event(
            OutboxEvent(
                id=self._ids.new_uuid(),
                aggregate_type=aggregate_type,
                aggregate_id=aggregate_id,
                event_type=event_type,
                schema_version=_SCHEMA_EVENT_VERSION,
                payload=payload,
                occurred_at=now,
            )
        )

    @staticmethod
    def _audit(
        uow: SpecificationUnitOfWork,
        *,
        now: Any,
        actor_id: str,
        action: str,
        subject: str,
        outcome: str,
        details: dict[str, Any],
    ) -> AuditEntry:
        return uow.append_audit(
            occurred_at=now,
            actor_id=actor_id,
            action=action,
            subject=subject,
            outcome=outcome,
            details=details,
        )

    @staticmethod
    def _require_scope(uow: SpecificationUnitOfWork, scope_id: ScopeId) -> SpecificationScope:
        scope = uow.get_scope(scope_id)
        if scope is None:
            raise NotFoundError("scope not found")
        return scope

    @staticmethod
    def _require_artifact(uow: SpecificationUnitOfWork, artifact_id: ArtifactId) -> Artifact:
        artifact = uow.get_artifact(artifact_id)
        if artifact is None:
            raise NotFoundError("artifact not found")
        return artifact

    @staticmethod
    def _authorize_producer(actor: Actor, definition: ArtifactTypeDefinition) -> None:
        if actor.role not in definition.allowed_producer_roles:
            raise UnauthorizedProducerError(f"role {actor.role!r} cannot produce {definition.artifact_type.value}")

    @staticmethod
    def _authorize_admin(actor: Actor) -> None:
        if actor.role not in roles.ADMIN_ROLES:
            raise UnauthorizedActorError("operation reserved to maintainers/operators/system")

    @staticmethod
    def _authorize_human_or_system(actor: Actor) -> None:
        if actor.kind not in (ActorKind.HUMAN, ActorKind.SYSTEM):
            raise UnauthorizedActorError("agents cannot revoke approvals")

    def _provenance(self, actor: Actor, now: Any) -> Provenance:
        try:
            return Provenance.from_actor(actor, now)
        except InvalidValueError as exc:
            raise ApplicationError(str(exc)) from exc

    def _load_verified_content(
        self,
        *,
        artifact_type: ArtifactType,
        version: ArtifactVersion,
    ) -> dict[str, Any]:
        try:
            raw = self._content_store.load(version.content_ref)
        except FileNotFoundError as exc:
            raise ContentIntegrityError("artifact content is missing") from exc
        try:
            recomputed = ContentHash(compute_content_hash(artifact_type.value, version.schema_version.value, raw))
            if recomputed != version.content_hash:
                raise ContentIntegrityError("stored content hash does not match artifact version")
            return parse_canonical_json(raw)
        except CanonicalizationError as exc:
            raise ContentIntegrityError(str(exc)) from exc

    def _load_configuration(
        self,
        uow: SpecificationUnitOfWork,
        scope: SpecificationScope,
        *,
        artifact_type: ArtifactType,
        schema_version: SchemaVersion,
    ) -> tuple[ArtifactTypeDefinition, ArtifactProfile, ValidationRuleSet]:
        definition = uow.get_type_definition(artifact_type, schema_version)
        if definition is None:
            # La version de schéma exacte est vérifiée lors de la validation/proposition.
            raise RuleSetUnavailableError("artifact type definition not found")
        profile = uow.get_profile(scope.profile_key, scope.profile_version)
        if profile is None:
            raise RuleSetUnavailableError("artifact profile not found")
        rule_set = uow.get_rule_set(profile.rule_set_key, profile.rule_set_version)
        if rule_set is None:
            raise RuleSetUnavailableError("validation rule set not found")
        return definition, profile, rule_set

    # ------------------------------------------------------------------ commands

    def create_scope(self, command: CreateScopeCommand) -> ScopeResult:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        self._authorize_admin(actor)
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "CreateScope", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return ScopeResult.model_validate(cached)
            profile = uow.get_profile(command.profile_key, command.profile_version)
            if profile is None:
                raise RuleSetUnavailableError("artifact profile not found")
            scope_id = ScopeId(command.scope_id)
            existing = uow.get_scope(scope_id)
            if existing is not None:
                if existing.project_key != command.project_key or existing.change_key != command.change_key:
                    raise VersionConflictError("scope already exists with a different identity")
                result = ScopeResult(
                    scope_id=scope_id.value,
                    project_key=existing.project_key,
                    change_key=existing.change_key,
                    profile_key=existing.profile_key,
                    profile_version=existing.profile_version,
                    status=existing.status,
                    created=False,
                )
                self._save_command(
                    uow,
                    key=command.idempotency_key,
                    command_type="CreateScope",
                    actor_id=actor.actor_id,
                    payload_hash=payload_hash,
                    result=result.model_dump(mode="json"),
                    now=self._clock.now(),
                )
                uow.commit()
                return result
            if uow.find_scope(command.project_key, command.change_key) is not None:
                raise VersionConflictError("a scope already exists for this project/change")
            now = self._clock.now()
            scope = SpecificationScope(
                id=scope_id,
                project_key=command.project_key,
                change_key=command.change_key,
                profile_key=command.profile_key,
                profile_version=command.profile_version,
                created_at=now,
            )
            uow.save_scope(scope, created=True)
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="scope.created",
                subject=scope.id.value.hex,
                outcome="SUCCESS",
                details={"project_key": scope.project_key, "profile": f"{scope.profile_key}@{scope.profile_version}"},
            )
            result = ScopeResult(
                scope_id=scope.id.value,
                project_key=scope.project_key,
                change_key=scope.change_key,
                profile_key=scope.profile_key,
                profile_version=scope.profile_version,
                status=scope.status,
                created=True,
            )
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="CreateScope",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def propose_artifact_version(self, command: ProposeArtifactVersionCommand) -> ArtifactVersionResult:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "ProposeArtifactVersion", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return ArtifactVersionResult.model_validate(cached)
            scope = self._require_scope(uow, ScopeId(command.scope_id))
            schema_version = SchemaVersion(command.schema_version)
            definition = uow.get_type_definition(command.artifact_type, schema_version)
            if definition is None:
                raise NotFoundError("artifact type definition not found for type/schema_version")
            self._authorize_producer(actor, definition)
            profile = uow.get_profile(scope.profile_key, scope.profile_version)
            if profile is None:
                raise RuleSetUnavailableError("artifact profile not found")
            try:
                canonical_bytes = canonicalize_content(command.content)
                content_hash = ContentHash(
                    compute_content_hash(command.artifact_type.value, schema_version.value, canonical_bytes)
                )
            except CanonicalizationError as exc:
                raise CanonicalizationError(str(exc)) from exc
            now = self._clock.now()
            provenance = self._provenance(actor, now)
            upstream_refs = tuple(ref.to_domain() for ref in command.upstream_refs)
            if len(set(upstream_refs)) != len(upstream_refs):
                raise InvalidValueError("upstream_refs must not contain duplicates")
            if command.artifact_id is None:
                if command.expected_version not in (None, 0):
                    raise VersionConflictError("expected_version must be empty for a new artifact")
                artifact_id = ArtifactId(self._ids.new_uuid())
                version_id = ArtifactVersionId(self._ids.new_uuid())
                content_ref = self._content_store.store(content_hash.value, canonical_bytes)
                artifact = Artifact.create(
                    artifact_id=artifact_id,
                    scope_id=scope.id,
                    artifact_type=command.artifact_type,
                    version_id=version_id,
                    schema_version=schema_version,
                    content_hash=content_hash,
                    content_ref=content_ref,
                    provenance=provenance,
                    created_at=now,
                    upstream_refs=upstream_refs,
                )
                original_revision: int | None = None
                version = artifact.versions[0]
            else:
                artifact = self._require_artifact(uow, ArtifactId(command.artifact_id))
                if artifact.scope_id != scope.id:
                    raise InvalidValueError("artifact does not belong to scope")
                if artifact.artifact_type is not command.artifact_type:
                    raise InvalidValueError("artifact_type does not match existing artifact")
                if command.expected_version is not None and command.expected_version != artifact.revision:
                    raise VersionConflictError("artifact revision does not match expected_version")
                existing_version = artifact.find_version_by_hash(content_hash)
                if existing_version is not None:
                    result = ArtifactVersionResult(
                        artifact_id=artifact.id.value,
                        version_id=existing_version.id.value,
                        version_number=existing_version.version_number,
                        content_hash=existing_version.content_hash.value,
                        schema_version=existing_version.schema_version.value,
                        status=existing_version.status.value,
                        freshness=existing_version.freshness.value,
                        created=False,
                        artifact_revision=artifact.revision,
                        supersedes_version_id=existing_version.supersedes_version_id.value
                        if existing_version.supersedes_version_id is not None
                        else None,
                    )
                    self._save_command(
                        uow,
                        key=command.idempotency_key,
                        command_type="ProposeArtifactVersion",
                        actor_id=actor.actor_id,
                        payload_hash=payload_hash,
                        result=result.model_dump(mode="json"),
                        now=now,
                    )
                    uow.commit()
                    return result
                original_revision = artifact.revision
                version_id = ArtifactVersionId(self._ids.new_uuid())
                content_ref = self._content_store.store(content_hash.value, canonical_bytes)
                version = artifact.add_version(
                    version_id=version_id,
                    schema_version=schema_version,
                    content_hash=content_hash,
                    content_ref=content_ref,
                    provenance=provenance,
                    upstream_refs=upstream_refs,
                    created_at=now,
                    supersedes_version_id=artifact.latest_version.id,
                )
                uow.save_artifact(artifact, expected_revision=original_revision)
            if original_revision is None:
                uow.save_artifact(artifact, expected_revision=None)
            try:
                parsed = parse_canonical_json(canonical_bytes)
                elements, duplicate_errors = extract_trace_elements(command.artifact_type.value, parsed)
                if not duplicate_errors:
                    uow.save_trace_elements(version.id, [(element.kind, element.key.value) for element in elements])
            except CanonicalizationError:  # pragma: no cover - canonical_bytes are valid here
                pass
            ref = artifact.version_ref(version.id)
            self._emit(
                uow,
                aggregate_type="artifact",
                aggregate_id=artifact.id.value,
                event_type="ArtifactVersionCreated",
                payload={
                    "artifact_ref": _ref_to_dict(ref),
                    "artifact_id": str(artifact.id.value),
                    "artifact_type": artifact.artifact_type.value,
                    "scope_id": str(scope.id.value),
                    "version_id": str(version.id.value),
                    "version_number": version.version_number,
                    "created": True,
                },
                now=now,
            )
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="artifact.version.created",
                subject=str(artifact.id.value),
                outcome="SUCCESS",
                details={
                    "version": version.version_number,
                    "content_hash": content_hash.value,
                    "artifact_type": artifact.artifact_type.value,
                },
            )
            result = ArtifactVersionResult(
                artifact_id=artifact.id.value,
                version_id=version.id.value,
                version_number=version.version_number,
                content_hash=version.content_hash.value,
                schema_version=version.schema_version.value,
                status=version.status.value,
                freshness=version.freshness.value,
                created=True,
                artifact_revision=artifact.revision,
                supersedes_version_id=version.supersedes_version_id.value
                if version.supersedes_version_id is not None
                else None,
            )
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="ProposeArtifactVersion",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def submit_for_validation(self, command: SubmitForValidationCommand) -> ValidationResultModel:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "SubmitForValidation", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return ValidationResultModel.model_validate(cached)
            artifact = self._require_artifact(uow, ArtifactId(command.artifact_id))
            if command.expected_version is not None and command.expected_version != artifact.revision:
                raise VersionConflictError("artifact revision does not match expected_version")
            original_revision = artifact.revision
            version = artifact.find_version(ArtifactVersionId(command.version_id))
            scope = self._require_scope(uow, artifact.scope_id)
            definition = uow.get_type_definition(artifact.artifact_type, version.schema_version)
            if definition is None:
                raise RuleSetUnavailableError("artifact type definition not found for version schema")
            if actor.role not in definition.allowed_producer_roles and actor.kind is not ActorKind.SYSTEM:
                raise UnauthorizedProducerError("actor is not authorized to submit this artifact type for validation")
            if version.status is not ArtifactStatus.DRAFT:
                raise InvalidTransitionError("only a DRAFT version can be submitted for validation")
            profile = uow.get_profile(scope.profile_key, scope.profile_version)
            if profile is None:
                raise RuleSetUnavailableError("artifact profile not found")
            rule_set = uow.get_rule_set(profile.rule_set_key, profile.rule_set_version)
            if rule_set is None:
                raise RuleSetUnavailableError("validation rule set not found")
            content = self._load_verified_content(artifact_type=artifact.artifact_type, version=version)
            now = self._clock.now()
            findings: list[ValidationFinding] = []
            schema_errors = self._schema_validator.validate(definition.schema, content)
            for error in schema_errors:
                findings.append(
                    ValidationFinding(
                        code="SCHEMA_VIOLATION",
                        severity=FindingSeverity.BLOCKING,
                        path="$",
                        message=error[:500],
                        blocking=True,
                    )
                )
            # Structure/IDs/markup et règles métier.
            findings.extend(
                evaluate_business_rules(artifact_type=artifact.artifact_type.value, content=content, rule_set=rule_set)
            )
            elements, duplicate_errors = extract_trace_elements(artifact.artifact_type.value, content)
            for error in duplicate_errors:
                if not any(f.code == "DUPLICATE_ELEMENT_KEY" and error in f.message for f in findings):
                    findings.append(
                        ValidationFinding(
                            code="DUPLICATE_ELEMENT_KEY",
                            severity=FindingSeverity.BLOCKING,
                            path="$",
                            message=error,
                            blocking=True,
                        )
                    )
            # Dépendances et profil.
            dependency_findings = self._validate_dependencies(uow, artifact, version, scope, profile, now)
            findings.extend(dependency_findings)
            semantic_required = profile.semantic_review_required
            advisory: SemanticAdvisory | None = None
            if semantic_required:
                if self._semantic_analysis is None:
                    advisory = SemanticAdvisory(
                        available=False, findings=(), notes="semantic analysis port unavailable"
                    )
                else:
                    advisory = self._semantic_analysis.analyze(
                        SemanticAnalysisRequest(
                            artifact_ref=artifact.version_ref(version.id),
                            artifact_type=artifact.artifact_type,
                            schema_version=version.schema_version,
                            content=content,
                            rule_set_version=f"{rule_set.rule_set_key}@v{rule_set.version}",
                            profile_version=f"{profile.profile_key}@v{profile.version}",
                        )
                    )
            blocking = any(finding.blocking for finding in findings)
            if blocking:
                outcome = ValidationOutcome.FAILED
            elif semantic_required and (advisory is None or not advisory.available or bool(advisory.findings)):
                outcome = ValidationOutcome.NEEDS_REVIEW
            else:
                outcome = ValidationOutcome.PASSED
            report_id = ValidationReportId(self._ids.new_uuid())
            target_ref = artifact.version_ref(version.id)
            input_hashes = (version.content_hash.value, *(ref.content_hash.value for ref in version.upstream_refs))
            report = ValidationReport(
                id=report_id,
                target_ref=target_ref,
                schema_version=version.schema_version,
                rule_set_version=f"{rule_set.rule_set_key}@v{rule_set.version}",
                profile_version=f"{profile.profile_key}@v{profile.version}",
                outcome=outcome,
                deterministic_findings=tuple(findings),
                engine_version=ENGINE_VERSION,
                input_hashes=input_hashes,
                created_at=now,
                semantic_advisory=advisory,
            )
            uow.save_validation_report(report)
            if not duplicate_errors:
                uow.save_trace_elements(version.id, [(element.kind, element.key.value) for element in elements])
            promoted = outcome is ValidationOutcome.PASSED
            if promoted:
                artifact.mark_validated(version.id, report_id, now)
                uow.save_artifact(artifact, expected_revision=original_revision)
            self._emit(
                uow,
                aggregate_type="artifact",
                aggregate_id=artifact.id.value,
                event_type="ValidationCompleted",
                payload={
                    "report_id": str(report_id.value),
                    "artifact_ref": _ref_to_dict(target_ref),
                    "outcome": outcome.value,
                    "promoted": promoted,
                },
                now=now,
            )
            if promoted:
                self._emit(
                    uow,
                    aggregate_type="artifact",
                    aggregate_id=artifact.id.value,
                    event_type="ArtifactValidated",
                    payload={"artifact_ref": _ref_to_dict(target_ref), "version_id": str(version.id.value)},
                    now=now,
                )
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="artifact.validation.completed",
                subject=str(artifact.id.value),
                outcome=outcome.value,
                details={"report_id": str(report_id.value), "promoted": promoted, "findings": len(findings)},
            )
            result = ValidationResultModel(
                report_id=report_id.value,
                artifact_id=artifact.id.value,
                version_id=version.id.value,
                version_number=version.version_number,
                content_hash=version.content_hash.value,
                schema_version=version.schema_version.value,
                outcome=outcome.value,
                promoted=promoted,
                findings=[_finding_to_model(finding) for finding in findings],
                semantic_advisory=_advisory_to_model(advisory),
            )
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="SubmitForValidation",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def _validate_dependencies(
        self,
        uow: SpecificationUnitOfWork,
        artifact: Artifact,
        version: ArtifactVersion,
        scope: SpecificationScope,
        profile: ArtifactProfile,
        now: Any,
    ) -> list[ValidationFinding]:
        findings: list[ValidationFinding] = []
        scope_artifacts = uow.list_artifacts_by_scope(scope.id)
        by_id = {item.id: item for item in scope_artifacts}
        if artifact.id not in by_id:
            by_id[artifact.id] = artifact
        for upstream_ref in version.upstream_refs:
            if upstream_ref.artifact_id == artifact.id:
                findings.append(
                    ValidationFinding(
                        "DEPENDENCY_CYCLE",
                        FindingSeverity.BLOCKING,
                        "$.upstream_refs",
                        "artifact cannot depend on itself",
                        True,
                    )
                )
                continue
            upstream_artifact = by_id.get(upstream_ref.artifact_id) or uow.get_artifact(upstream_ref.artifact_id)
            if upstream_artifact is None:
                findings.append(
                    ValidationFinding(
                        "UPSTREAM_NOT_FOUND",
                        FindingSeverity.BLOCKING,
                        "$.upstream_refs",
                        "referenced upstream artifact does not exist",
                        True,
                    )
                )
                continue
            if upstream_artifact.scope_id != scope.id:
                findings.append(
                    ValidationFinding(
                        "CROSS_SCOPE_DEPENDENCY",
                        FindingSeverity.BLOCKING,
                        "$.upstream_refs",
                        "upstream dependency is in another scope",
                        True,
                    )
                )
                continue
            matches = [
                candidate
                for candidate in upstream_artifact.versions
                if candidate.version_number == upstream_ref.version
                and candidate.content_hash == upstream_ref.content_hash
                and candidate.schema_version == upstream_ref.schema_version
            ]
            if not matches:
                findings.append(
                    ValidationFinding(
                        "UPSTREAM_VERSION_NOT_FOUND",
                        FindingSeverity.BLOCKING,
                        "$.upstream_refs",
                        "referenced upstream version does not match",
                        True,
                    )
                )
        if self._has_dependency_cycle(by_id, artifact.id, version.upstream_refs):
            findings.append(
                ValidationFinding(
                    "DEPENDENCY_CYCLE",
                    FindingSeverity.BLOCKING,
                    "$.upstream_refs",
                    "artifact dependency graph contains a cycle",
                    True,
                )
            )
        required_types = profile.required_types
        for required_type in sorted(required_types, key=lambda item: item.value):
            if required_type is artifact.artifact_type:
                continue
            candidates = [item for item in by_id.values() if item.artifact_type is required_type]
            if not candidates:
                findings.append(
                    ValidationFinding(
                        "PROFILE_REQUIRED_TYPE_MISSING",
                        FindingSeverity.BLOCKING,
                        "$.profile",
                        f"required artifact type {required_type.value} is missing in scope",
                        True,
                    )
                )
                continue
            if not any(
                candidate.current_approved_version is not None
                and candidate.current_approved_version.is_dependency_satisfied_at(now)
                for candidate in candidates
            ):
                findings.append(
                    ValidationFinding(
                        "PROFILE_REQUIRED_TYPE_NOT_APPROVED",
                        FindingSeverity.BLOCKING,
                        "$.profile",
                        f"required artifact type {required_type.value} has no approved fresh version",
                        True,
                    )
                )
        for required_upstream_type in profile.required_upstream_for(artifact.artifact_type):
            refs = [ref for ref in version.upstream_refs]
            matching_refs: list[tuple[ArtifactRef, ArtifactVersion]] = []
            for ref in refs:
                upstream_artifact = by_id.get(ref.artifact_id)
                if upstream_artifact is not None and upstream_artifact.artifact_type is required_upstream_type:
                    try:
                        upstream_version = upstream_artifact.find_version_by_number(ref.version)
                    except InvalidValueError:
                        continue
                    matching_refs.append((ref, upstream_version))
            if not matching_refs:
                findings.append(
                    ValidationFinding(
                        "REQUIRED_UPSTREAM_MISSING",
                        FindingSeverity.BLOCKING,
                        "$.upstream_refs",
                        f"required upstream type {required_upstream_type.value} is missing",
                        True,
                    )
                )
                continue
            if not any(upstream_version.is_dependency_satisfied_at(now) for _, upstream_version in matching_refs):
                findings.append(
                    ValidationFinding(
                        "UPSTREAM_NOT_APPROVED",
                        FindingSeverity.BLOCKING,
                        "$.upstream_refs",
                        f"required upstream type {required_upstream_type.value} is not approved and fresh",
                        True,
                    )
                )
        return findings

    @staticmethod
    def _has_dependency_cycle(
        artifacts_by_id: dict[ArtifactId, Artifact],
        current_artifact_id: ArtifactId,
        extra_upstream_refs: tuple[ArtifactRef, ...],
    ) -> bool:
        outgoing: dict[ArtifactId, set[ArtifactId]] = {}
        for artifact_id, item in artifacts_by_id.items():
            targets: set[ArtifactId] = set()
            for candidate in item.versions:
                targets.update(ref.artifact_id for ref in candidate.upstream_refs)
            outgoing[artifact_id] = targets
        current_targets = outgoing.get(current_artifact_id, set())
        current_targets.update(ref.artifact_id for ref in extra_upstream_refs)
        outgoing[current_artifact_id] = current_targets
        visiting: set[ArtifactId] = set()
        visited: set[ArtifactId] = set()

        def visit(node: ArtifactId) -> bool:
            if node in visiting:
                return True
            if node in visited:
                return False
            visiting.add(node)
            for neighbour in outgoing.get(node, set()):
                if neighbour == current_artifact_id:
                    return True
                if visit(neighbour):
                    return True
            visiting.remove(node)
            visited.add(node)
            return False

        return visit(current_artifact_id)

    # ------------------------------------------------------------------ approvals

    def request_artifact_approval(self, command: RequestArtifactApprovalCommand) -> ApprovalResultModel:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "RequestArtifactApproval", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return ApprovalResultModel.model_validate(cached)
            artifact = self._require_artifact(uow, ArtifactId(command.artifact_id))
            if command.expected_version is not None and command.expected_version != artifact.revision:
                raise VersionConflictError("artifact revision does not match expected_version")
            original_revision = artifact.revision
            version = artifact.find_version(ArtifactVersionId(command.version_id))
            scope = self._require_scope(uow, artifact.scope_id)
            definition, profile, _rule_set = self._load_configuration(
                uow, scope, artifact_type=artifact.artifact_type, schema_version=version.schema_version
            )
            self._authorize_producer(actor, definition)
            if version.status is not ArtifactStatus.VALIDATED:
                raise InvalidTransitionError("only a VALIDATED version can request approval")
            now = self._clock.now()
            mode = profile.approval_mode_for(artifact.artifact_type, definition.default_approval_mode)
            if mode is ApprovalMode.NOT_APPLICABLE:
                raise InvalidTransitionError("this artifact type is not subject to approval")
            if mode is ApprovalMode.POLICY_AUTO:
                binding = ApprovalBinding(
                    approval_ref=f"policy:{artifact.id.value.hex}:{version.id.value.hex}",
                    mode=ApprovalMode.POLICY_AUTO,
                    decision=ApprovalDecisionOutcome.APPROVED,
                    content_hash=version.content_hash,
                    schema_version=version.schema_version,
                    decided_at=now,
                )
                result = self._apply_positive_binding(uow, artifact, version, binding, original_revision, actor, now)
                self._save_command(
                    uow,
                    key=command.idempotency_key,
                    command_type="RequestArtifactApproval",
                    actor_id=actor.actor_id,
                    payload_hash=payload_hash,
                    result=result.model_dump(mode="json"),
                    now=now,
                )
                uow.commit()
                return result
            # HUMAN via Human Approval gateway
            approval_ref = self._approval_gateway.request_approval(
                ApprovalRequestData(
                    artifact_ref=artifact.version_ref(version.id),
                    artifact_type=artifact.artifact_type,
                    scope_id=scope.id.value,
                    requested_by=actor.actor_id,
                    policy_version=f"{profile.profile_key}@v{profile.version}",
                )
            )
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="artifact.approval.requested",
                subject=str(artifact.id.value),
                outcome="REQUESTED",
                details={
                    "approval_ref": approval_ref,
                    "version": version.version_number,
                    "content_hash": version.content_hash.value,
                },
            )
            decision = self._approval_gateway.get_decision(approval_ref)
            if decision is None:
                result = ApprovalResultModel(
                    outcome="PENDING",
                    artifact_id=artifact.id.value,
                    version_id=version.id.value,
                    version_number=version.version_number,
                    approval_ref=approval_ref,
                )
            else:
                result = self._apply_human_decision(uow, artifact, version, decision, original_revision, actor, now)
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="RequestArtifactApproval",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def apply_approval_decision(self, command: ApplyApprovalDecisionCommand) -> ApprovalResultModel:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        if actor.kind is not ActorKind.SYSTEM:
            raise UnauthorizedActorError("approval decisions can only be consumed by a system adapter")
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "ApplyApprovalDecision", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return ApprovalResultModel.model_validate(cached)
            artifact = self._require_artifact(uow, ArtifactId(command.artifact_id))
            if command.expected_version is not None and command.expected_version != artifact.revision:
                raise VersionConflictError("artifact revision does not match expected_version")
            original_revision = artifact.revision
            version = artifact.find_version(ArtifactVersionId(command.version_id))
            now = self._clock.now()
            decision = self._approval_gateway.get_decision(command.approval_ref)
            if decision is None:
                result = ApprovalResultModel(
                    outcome="PENDING",
                    artifact_id=artifact.id.value,
                    version_id=version.id.value,
                    version_number=version.version_number,
                    approval_ref=command.approval_ref,
                )
            else:
                result = self._apply_human_decision(uow, artifact, version, decision, original_revision, actor, now)
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="ApplyApprovalDecision",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def _apply_human_decision(
        self,
        uow: SpecificationUnitOfWork,
        artifact: Artifact,
        version: ArtifactVersion,
        decision: ApprovalDecisionData,
        original_revision: int,
        actor: Actor,
        now: Any,
    ) -> ApprovalResultModel:
        if (
            decision.content_hash != version.content_hash.value
            or decision.schema_version != version.schema_version.value
        ):
            raise ApprovalMismatchError("approval decision does not match version content hash/schema")
        if version.status not in (ArtifactStatus.VALIDATED, ArtifactStatus.APPROVED):
            raise InvalidTransitionError("approval decision requires a VALIDATED version")
        for existing_version in artifact.versions:
            for existing_binding in existing_version.approval_bindings:
                if existing_binding.approval_ref == decision.approval_ref:
                    raise ApprovalMismatchError("approval_ref has already been consumed")
        if decision.expires_at is not None and now > decision.expires_at:
            binding = ApprovalBinding(
                approval_ref=decision.approval_ref,
                mode=ApprovalMode.HUMAN,
                decision=decision.decision,
                content_hash=version.content_hash,
                schema_version=version.schema_version,
                decided_at=decision.decided_at,
                approver_id=decision.approver_id,
                expires_at=decision.expires_at,
                status=ApprovalBindingStatus.EXPIRED,
                invalidated_at=now,
                reason="approval decision expired",
            )
            artifact.record_approval_decision(version.id, binding, now)
            uow.save_artifact(artifact, expected_revision=original_revision)
            self._emit(
                uow,
                aggregate_type="artifact",
                aggregate_id=artifact.id.value,
                event_type="ApprovalBindingInvalidated",
                payload={
                    "artifact_ref": _ref_to_dict(artifact.version_ref(version.id)),
                    "approval_ref": decision.approval_ref,
                    "status": "EXPIRED",
                },
                now=now,
            )
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="artifact.approval.expired",
                subject=str(artifact.id.value),
                outcome="EXPIRED",
                details={"approval_ref": decision.approval_ref},
            )
            return ApprovalResultModel(
                outcome="EXPIRED",
                artifact_id=artifact.id.value,
                version_id=version.id.value,
                version_number=version.version_number,
                approval_ref=decision.approval_ref,
                reason="expired",
            )
        if decision.decision is ApprovalDecisionOutcome.REJECTED:
            binding = ApprovalBinding(
                approval_ref=decision.approval_ref,
                mode=ApprovalMode.HUMAN,
                decision=ApprovalDecisionOutcome.REJECTED,
                content_hash=version.content_hash,
                schema_version=version.schema_version,
                decided_at=decision.decided_at,
                approver_id=decision.approver_id,
                expires_at=decision.expires_at,
                status=ApprovalBindingStatus.INVALIDATED,
                invalidated_at=now,
                reason=decision.rationale or "rejected by human approver",
            )
            artifact.record_approval_decision(version.id, binding, now)
            uow.save_artifact(artifact, expected_revision=original_revision)
            self._audit(
                uow,
                now=now,
                actor_id=decision.approver_id or actor.actor_id,
                action="artifact.approval.rejected",
                subject=str(artifact.id.value),
                outcome="REJECTED",
                details={"approval_ref": decision.approval_ref},
            )
            return ApprovalResultModel(
                outcome="REJECTED",
                artifact_id=artifact.id.value,
                version_id=version.id.value,
                version_number=version.version_number,
                approval_ref=decision.approval_ref,
                reason=decision.rationale,
            )
        if decision.approver_id is None or not decision.approver_id.strip():
            raise ApprovalMismatchError("human approval requires an approver_id")
        binding = ApprovalBinding(
            approval_ref=decision.approval_ref,
            mode=ApprovalMode.HUMAN,
            decision=ApprovalDecisionOutcome.APPROVED,
            content_hash=version.content_hash,
            schema_version=version.schema_version,
            decided_at=decision.decided_at,
            approver_id=decision.approver_id,
            expires_at=decision.expires_at,
        )
        return self._apply_positive_binding(uow, artifact, version, binding, original_revision, actor, now)

    def _apply_positive_binding(
        self,
        uow: SpecificationUnitOfWork,
        artifact: Artifact,
        version: ArtifactVersion,
        binding: ApprovalBinding,
        original_revision: int,
        actor: Actor,
        now: Any,
    ) -> ApprovalResultModel:
        old_ref: ArtifactRef | None = None
        previous_approved = artifact.current_approved_version
        if previous_approved is not None and previous_approved.id != version.id:
            old_ref = artifact.version_ref(previous_approved.id)
        new_ref = artifact.version_ref(version.id)
        superseded_id = artifact.approve(version.id, binding, now)
        uow.save_artifact(artifact, expected_revision=original_revision)
        self._emit(
            uow,
            aggregate_type="artifact",
            aggregate_id=artifact.id.value,
            event_type="ArtifactApproved",
            payload={
                "artifact_ref": _ref_to_dict(new_ref),
                "version_id": str(version.id.value),
                "approval_ref": binding.approval_ref,
                "mode": binding.mode.value,
                "approver_id": binding.approver_id,
            },
            now=now,
        )
        if superseded_id is not None and old_ref is not None:
            self._emit(
                uow,
                aggregate_type="artifact",
                aggregate_id=artifact.id.value,
                event_type="ArtifactSuperseded",
                payload={"artifact_ref": _ref_to_dict(old_ref), "superseded_by": _ref_to_dict(new_ref)},
                now=now,
            )
            self._propagate_staleness(uow, artifact.scope_id, old_ref, new_ref, now, actor)
        self._audit(
            uow,
            now=now,
            actor_id=actor.actor_id,
            action="artifact.approved",
            subject=str(artifact.id.value),
            outcome="APPROVED",
            details={
                "version": version.version_number,
                "approval_ref": binding.approval_ref,
                "mode": binding.mode.value,
            },
        )
        return ApprovalResultModel(
            outcome="APPROVED",
            artifact_id=artifact.id.value,
            version_id=version.id.value,
            version_number=version.version_number,
            approval_ref=binding.approval_ref,
        )

    def _propagate_staleness(
        self,
        uow: SpecificationUnitOfWork,
        scope_id: ScopeId,
        old_ref: ArtifactRef,
        new_ref: ArtifactRef,
        now: Any,
        actor: Actor,
    ) -> None:
        for scope_artifact in uow.list_artifacts_by_scope(scope_id):
            original_revision = scope_artifact.revision
            changed = False
            for dependent_version in scope_artifact.dependents_on(old_ref):
                if dependent_version.status is ArtifactStatus.SUPERSEDED:
                    continue
                marked = scope_artifact.mark_version_stale(
                    dependent_version.id,
                    reason=f"upstream {old_ref.artifact_id.value} v{old_ref.version} was superseded",
                    upstream_ref=old_ref,
                    at=now,
                )
                if marked:
                    changed = True
                    self._emit(
                        uow,
                        aggregate_type="artifact",
                        aggregate_id=scope_artifact.id.value,
                        event_type="ArtifactBecameStale",
                        payload={
                            "artifact_ref": _ref_to_dict(scope_artifact.version_ref(dependent_version.id)),
                            "upstream_ref": _ref_to_dict(old_ref),
                            "replacement_ref": _ref_to_dict(new_ref),
                        },
                        now=now,
                    )
                    self._audit(
                        uow,
                        now=now,
                        actor_id=actor.actor_id,
                        action="artifact.became_stale",
                        subject=str(scope_artifact.id.value),
                        outcome="STALE",
                        details={
                            "version": dependent_version.version_number,
                            "upstream_artifact_id": str(old_ref.artifact_id.value),
                        },
                    )
            if changed:
                uow.save_artifact(scope_artifact, expected_revision=original_revision)

    def revoke_approval(self, command: RevokeApprovalCommand) -> ApprovalResultModel:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        self._authorize_human_or_system(actor)
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "RevokeApproval", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return ApprovalResultModel.model_validate(cached)
            artifact = self._require_artifact(uow, ArtifactId(command.artifact_id))
            if command.expected_version is not None and command.expected_version != artifact.revision:
                raise VersionConflictError("artifact revision does not match expected_version")
            original_revision = artifact.revision
            version = artifact.find_version(ArtifactVersionId(command.version_id))
            now = self._clock.now()
            binding = artifact.invalidate_binding(version.id, ApprovalBindingStatus.REVOKED, now, command.reason)
            uow.save_artifact(artifact, expected_revision=original_revision)
            self._emit(
                uow,
                aggregate_type="artifact",
                aggregate_id=artifact.id.value,
                event_type="ApprovalBindingInvalidated",
                payload={
                    "artifact_ref": _ref_to_dict(artifact.version_ref(version.id)),
                    "approval_ref": binding.approval_ref,
                    "status": "REVOKED",
                },
                now=now,
            )
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="artifact.approval.revoked",
                subject=str(artifact.id.value),
                outcome="REVOKED",
                details={"approval_ref": binding.approval_ref, "reason": command.reason},
            )
            result = ApprovalResultModel(
                outcome="REVOKED",
                artifact_id=artifact.id.value,
                version_id=version.id.value,
                version_number=version.version_number,
                approval_ref=binding.approval_ref,
                reason=command.reason,
            )
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="RevokeApproval",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    # ------------------------------------------------------------------ external refs / traceability

    def record_external_reference(self, command: RecordExternalReferenceCommand) -> ExternalReferenceResult:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        if actor.role not in roles.EXTERNAL_REFERENCE_ROLES:
            raise UnauthorizedActorError("actor role cannot record external references")
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "RecordExternalReference", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return ExternalReferenceResult.model_validate(cached)
            scope = self._require_scope(uow, ScopeId(command.scope_id))
            content_hash = ContentHash(command.content_hash)
            external_ref = ExternalRef(
                kind=command.kind,
                external_id=command.external_id,
                external_version=command.external_version,
                content_hash=content_hash,
            )
            existing = uow.find_external_reference(
                scope.id, command.kind, command.external_id, command.external_version
            )
            now = self._clock.now()
            if existing is not None:
                if existing.ref != external_ref:
                    raise VersionConflictError("external reference already exists with different content hash")
                result = self._external_result(existing, created=False)
                self._save_command(
                    uow,
                    key=command.idempotency_key,
                    command_type="RecordExternalReference",
                    actor_id=actor.actor_id,
                    payload_hash=payload_hash,
                    result=result.model_dump(mode="json"),
                    now=now,
                )
                uow.commit()
                return result
            reference = ExternalReference(
                id=ExternalReferenceId(self._ids.new_uuid()),
                scope_id=scope.id,
                ref=external_ref,
                source_context=command.source_context,
                created_at=now,
            )
            uow.save_external_reference(reference)
            self._emit(
                uow,
                aggregate_type="external_reference",
                aggregate_id=reference.id.value,
                event_type="ExternalReferenceLinked",
                payload={
                    "external_reference_id": str(reference.id.value),
                    "scope_id": str(scope.id.value),
                    "kind": external_ref.kind.value,
                    "external_id": external_ref.external_id,
                    "external_version": external_ref.external_version,
                    "content_hash": external_ref.content_hash.value,
                },
                now=now,
            )
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="external_reference.recorded",
                subject=str(reference.id.value),
                outcome="SUCCESS",
                details={
                    "kind": external_ref.kind.value,
                    "external_id": external_ref.external_id,
                    "external_version": external_ref.external_version,
                },
            )
            result = self._external_result(reference, created=True)
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="RecordExternalReference",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    @staticmethod
    def _external_result(reference: ExternalReference, *, created: bool) -> ExternalReferenceResult:
        return ExternalReferenceResult(
            external_reference_id=reference.id.value,
            scope_id=reference.scope_id.value,
            kind=reference.ref.kind.value,
            external_id=reference.ref.external_id,
            external_version=reference.ref.external_version,
            content_hash=reference.ref.content_hash.value,
            created=created,
        )

    def add_trace_link(self, command: AddTraceLinkCommand) -> TraceLinkResult:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        if actor.role not in roles.TRACE_LINK_ROLES:
            raise UnauthorizedActorError("actor role cannot add trace links")
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "AddTraceLink", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return TraceLinkResult.model_validate(cached)
            scope = self._require_scope(uow, ScopeId(command.scope_id))
            from_node = command.from_node.to_domain()
            to_node = command.to_node.to_domain()
            now = self._clock.now()
            existing_link = uow.find_trace_link_by_idempotency(scope.id, command.idempotency_key)
            if existing_link is not None:
                result = TraceLinkResult(
                    link_id=existing_link.id.value,
                    scope_id=existing_link.scope_id.value,
                    status=existing_link.status,
                    relation=existing_link.relation.value,
                    created=False,
                )
                self._save_command(
                    uow,
                    key=command.idempotency_key,
                    command_type="AddTraceLink",
                    actor_id=actor.actor_id,
                    payload_hash=payload_hash,
                    result=result.model_dump(mode="json"),
                    now=now,
                )
                uow.commit()
                return result
            self._validate_node_exists(uow, scope, from_node)
            self._validate_node_exists(uow, scope, to_node)
            link = TraceLink(
                id=TraceLinkId(self._ids.new_uuid()),
                scope_id=scope.id,
                from_node=from_node,
                to_node=to_node,
                relation=command.relation,
                created_by=actor.actor_id,
                idempotency_key=command.idempotency_key,
                created_at=now,
            )
            existing_links = uow.list_trace_links_by_scope(scope.id)
            if would_create_cycle(existing_links, link):
                raise InvalidTraceLinkError("trace link would create a cycle")
            uow.save_trace_link(link)
            scope.bump_trace_revision()
            uow.save_scope(scope, created=False)
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="trace.link.added",
                subject=str(link.id.value),
                outcome="SUCCESS",
                details={
                    "relation": link.relation.value,
                    "from": from_node.canonical_key(),
                    "to": to_node.canonical_key(),
                },
            )
            result = TraceLinkResult(
                link_id=link.id.value,
                scope_id=scope.id.value,
                status=link.status,
                relation=link.relation.value,
                created=True,
            )
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="AddTraceLink",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    def _validate_node_exists(
        self, uow: SpecificationUnitOfWork, scope: SpecificationScope, node: TraceNodeRef
    ) -> None:
        if node.node_type is TraceNodeType.ARTIFACT:
            assert node.artifact_ref is not None
            self._require_ref_in_scope(uow, scope, node.artifact_ref)
            return
        if node.node_type is TraceNodeType.ELEMENT:
            assert node.artifact_ref is not None and node.element_kind is not None and node.element_key is not None
            artifact, version = self._require_ref_in_scope(uow, scope, node.artifact_ref)
            content = self._load_verified_content(artifact_type=artifact.artifact_type, version=version)
            elements, duplicate_errors = extract_trace_elements(artifact.artifact_type.value, content)
            if duplicate_errors:
                raise InvalidTraceLinkError("artifact contains duplicate trace elements")
            if not any(
                element.kind is node.element_kind and element.key.value == node.element_key.value
                for element in elements
            ):
                raise InvalidTraceLinkError("trace element does not exist in the referenced artifact version")
            return
        assert node.external_reference_id is not None
        reference = uow.get_external_reference(node.external_reference_id)
        if reference is None:
            raise InvalidTraceLinkError("referenced external reference does not exist")
        if reference.scope_id != scope.id:
            raise InvalidTraceLinkError("external reference belongs to another scope")

    def _require_ref_in_scope(
        self, uow: SpecificationUnitOfWork, scope: SpecificationScope, ref: ArtifactRef
    ) -> tuple[Artifact, ArtifactVersion]:
        artifact = uow.get_artifact(ref.artifact_id)
        if artifact is None:
            raise InvalidTraceLinkError("referenced artifact does not exist")
        if artifact.scope_id != scope.id:
            raise InvalidTraceLinkError("referenced artifact belongs to another scope")
        try:
            version = artifact.find_version_by_number(ref.version)
        except InvalidValueError as exc:
            raise InvalidTraceLinkError("referenced artifact version does not exist") from exc
        if version.content_hash != ref.content_hash or version.schema_version != ref.schema_version:
            raise InvalidTraceLinkError("referenced artifact version does not match content hash/schema")
        return artifact, version

    def retract_trace_link(self, command: RetractTraceLinkCommand) -> TraceLinkResult:
        payload_hash = _payload_hash(command.model_dump(mode="json"))
        actor = command.caller.to_domain()
        uow = self._uow_factory.create()
        uow.begin()
        try:
            cached = self._cached_result(uow, "RetractTraceLink", command.idempotency_key, payload_hash)
            if cached is not None:
                uow.commit()
                return TraceLinkResult.model_validate(cached)
            link = uow.get_trace_link(TraceLinkId(command.link_id))
            if link is None:
                raise NotFoundError("trace link not found")
            is_creator = actor.actor_id == link.created_by
            is_admin = actor.role in roles.ADMIN_ROLES
            if not (is_creator or is_admin):
                raise UnauthorizedActorError("only the creator or an authorized maintainer/operator can retract a link")
            now = self._clock.now()
            link.retract(actor_id=actor.actor_id, reason=command.reason, at=now)
            uow.save_trace_link(link)
            scope = uow.get_scope(link.scope_id)
            if scope is not None:
                scope.bump_trace_revision()
                uow.save_scope(scope, created=False)
            self._audit(
                uow,
                now=now,
                actor_id=actor.actor_id,
                action="trace.link.retracted",
                subject=str(link.id.value),
                outcome="RETRACTED",
                details={"reason": command.reason},
            )
            result = TraceLinkResult(
                link_id=link.id.value,
                scope_id=link.scope_id.value,
                status=link.status,
                relation=link.relation.value,
                created=False,
            )
            self._save_command(
                uow,
                key=command.idempotency_key,
                command_type="RetractTraceLink",
                actor_id=actor.actor_id,
                payload_hash=payload_hash,
                result=result.model_dump(mode="json"),
                now=now,
            )
            uow.commit()
            return result
        except Exception:
            uow.rollback()
            raise

    # ------------------------------------------------------------------ queries

    def get_artifact(self, artifact_id: UUID) -> ArtifactView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            artifact = self._require_artifact(uow, ArtifactId(artifact_id))
            now = self._clock.now()
            return self._artifact_view(artifact, now)
        finally:
            uow.rollback()

    def list_artifacts(self, scope_id: UUID) -> list[ArtifactView]:
        """Vue en lecture seule de tous les artefacts d'un scope (lecture applicative publiée)."""
        uow = self._uow_factory.create()
        uow.begin()
        try:
            self._require_scope(uow, ScopeId(scope_id))
            now = self._clock.now()
            artifacts = uow.list_artifacts_by_scope(ScopeId(scope_id))
            return [self._artifact_view(artifact, now) for artifact in artifacts]
        finally:
            uow.rollback()

    def get_artifact_content(self, artifact_id: UUID, version_number: int) -> dict[str, Any]:
        """Contenu canonique vérifié d'une version d'artefact (lecture applicative publiée)."""
        uow = self._uow_factory.create()
        uow.begin()
        try:
            artifact = self._require_artifact(uow, ArtifactId(artifact_id))
            try:
                version = artifact.find_version_by_number(version_number)
            except InvalidValueError as exc:
                raise NotFoundError("artifact version not found") from exc
            return self._load_verified_content(artifact_type=artifact.artifact_type, version=version)
        finally:
            uow.rollback()

    def get_version(self, artifact_id: UUID, version_number: int) -> ArtifactVersionView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            artifact = self._require_artifact(uow, ArtifactId(artifact_id))
            try:
                version = artifact.find_version_by_number(version_number)
            except InvalidValueError as exc:
                raise NotFoundError("artifact version not found") from exc
            return self._version_view(artifact, version, self._clock.now())
        finally:
            uow.rollback()

    def get_latest_approved(self, artifact_id: UUID) -> ArtifactVersionView | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            artifact = self._require_artifact(uow, ArtifactId(artifact_id))
            version = artifact.current_approved_version
            if version is None:
                return None
            return self._version_view(artifact, version, self._clock.now())
        finally:
            uow.rollback()

    def get_validation_report(self, report_id: UUID) -> ValidationReportView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            report = uow.get_validation_report(ValidationReportId(report_id))
            if report is None:
                raise NotFoundError("validation report not found")
            return self._report_view(report)
        finally:
            uow.rollback()

    def get_approval_status(self, artifact_id: UUID, version_id: UUID) -> ApprovalBindingView | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            artifact = self._require_artifact(uow, ArtifactId(artifact_id))
            version = artifact.find_version(ArtifactVersionId(version_id))
            binding = version.approval_binding
            if binding is None:
                return None
            now = self._clock.now()
            return self._binding_view(binding, now)
        finally:
            uow.rollback()

    def _binding_view(self, binding: ApprovalBinding, now: Any) -> ApprovalBindingView:
        return ApprovalBindingView(
            approval_ref=binding.approval_ref,
            mode=binding.mode.value,
            decision=binding.decision.value,
            approver_id=binding.approver_id,
            status=binding.status.value,
            valid_at_read=binding.is_valid_at(now),
            decided_at=binding.decided_at.isoformat(),
            expires_at=binding.expires_at.isoformat() if binding.expires_at is not None else None,
            reason=binding.reason,
        )

    def _version_view(self, artifact: Artifact, version: ArtifactVersion, now: Any) -> ArtifactVersionView:
        binding = version.approval_binding
        return ArtifactVersionView(
            artifact_id=artifact.id.value,
            version_id=version.id.value,
            version_number=version.version_number,
            schema_version=version.schema_version.value,
            content_hash=version.content_hash.value,
            content_ref=version.content_ref,
            status=version.status.value,
            freshness=version.freshness.value,
            approval_valid=version.approval_valid_at(now),
            usable=version.is_usable_at(now),
            supersedes_version_id=version.supersedes_version_id.value
            if version.supersedes_version_id is not None
            else None,
            stale_reason=version.stale_reason,
            approval_binding=self._binding_view(binding, now) if binding is not None else None,
            approval_history_count=len(version.approval_bindings),
        )

    def _artifact_view(self, artifact: Artifact, now: Any) -> ArtifactView:
        return ArtifactView(
            artifact_id=artifact.id.value,
            scope_id=artifact.scope_id.value,
            artifact_type=artifact.artifact_type.value,
            revision=artifact.revision,
            current_approved_version_id=artifact.current_approved_version_id.value
            if artifact.current_approved_version_id is not None
            else None,
            versions=[self._version_view(artifact, version, now) for version in artifact.versions],
        )

    @staticmethod
    def _report_view(report: ValidationReport) -> ValidationReportView:
        return ValidationReportView(
            report_id=report.id.value,
            target_ref=_ref_to_dict(report.target_ref),
            schema_version=report.schema_version.value,
            rule_set_version=report.rule_set_version,
            profile_version=report.profile_version,
            outcome=report.outcome.value,
            findings=[_finding_to_model(finding) for finding in report.deterministic_findings],
            semantic_advisory=_advisory_to_model(report.semantic_advisory),
            engine_version=report.engine_version,
            input_hashes=list(report.input_hashes),
            created_at=report.created_at.isoformat(),
        )

    def get_traceability_matrix(self, scope_id: UUID) -> TraceabilityMatrixView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            scope = self._require_scope(uow, ScopeId(scope_id))
            profile = uow.get_profile(scope.profile_key, scope.profile_version)
            if profile is None:
                raise RuleSetUnavailableError("artifact profile not found")
            now = self._clock.now()
            artifacts = uow.list_artifacts_by_scope(scope.id)
            requirements: list[Any] = []
            tasks: list[Any] = []
            from ..domain.traceability import RequirementInput, TaskInput

            for artifact in artifacts:
                for version in artifact.versions:
                    if version.status is not ArtifactStatus.APPROVED or version.freshness is not Freshness.FRESH:
                        continue
                    if not version.approval_valid_at(now):
                        continue
                    ref = artifact.version_ref(version.id)
                    if artifact.artifact_type is ArtifactType.FUNCTIONAL_SPECIFICATION:
                        content = self._load_verified_content(artifact_type=artifact.artifact_type, version=version)
                        elements, _ = extract_trace_elements(artifact.artifact_type.value, content)
                        for element in elements:
                            if element.kind is TraceElementKind.REQUIREMENT:
                                requirements.append(
                                    RequirementInput(artifact_ref=ref, requirement_key=element.key.value)
                                )
                    elif artifact.artifact_type is ArtifactType.TASK:
                        content = self._load_verified_content(artifact_type=artifact.artifact_type, version=version)
                        task_key = content.get("taskKey")
                        kind = content.get("kind")
                        justification = content.get("choreJustification")
                        if isinstance(task_key, str):
                            tasks.append(
                                TaskInput(
                                    artifact_ref=ref,
                                    task_key=task_key,
                                    is_chore=kind == "chore",
                                    chore_justified=isinstance(justification, str) and bool(justification.strip()),
                                )
                            )
            links = uow.list_trace_links_by_scope(scope.id)
            external_refs: list[ExternalReference] = []
            seen_external: set[UUID] = set()
            for link in links:
                for node in (link.from_node, link.to_node):
                    if node.node_type is TraceNodeType.EXTERNAL_REFERENCE and node.external_reference_id is not None:
                        ext_id = node.external_reference_id
                        if ext_id.value not in seen_external:
                            ext_ref = uow.get_external_reference(ext_id)
                            if ext_ref is not None:
                                external_refs.append(ext_ref)
                                seen_external.add(ext_id.value)
            coverage = compute_coverage(
                requirements=requirements,
                tasks=tasks,
                links=links,
                external_references=external_refs,
                require_evidence=profile.require_evidence,
            )
            req_views = [
                RequirementCoverageView(
                    artifact_id=item.artifact_ref.artifact_id.value,
                    version=item.artifact_ref.version,
                    requirement_key=item.requirement_key,
                    covered=item.covered,
                    has_task=item.has_task,
                    has_evidence=item.has_evidence,
                    gaps=list(item.gaps),
                )
                for item in coverage.requirements
            ]
            uncovered = [view for view in req_views if not view.covered]
            orphans = [
                OrphanTaskView(
                    artifact_id=item.artifact_ref.artifact_id.value,
                    version=item.artifact_ref.version,
                    task_key=item.task_key,
                )
                for item in coverage.orphan_tasks
            ]
            return TraceabilityMatrixView(
                scope_id=scope.id.value,
                requirements=req_views,
                uncovered_requirements=uncovered,
                orphan_tasks=orphans,
                covered_count=coverage.covered_count,
            )
        finally:
            uow.rollback()

    def list_uncovered_requirements(self, scope_id: UUID) -> list[RequirementCoverageView]:
        return self.get_traceability_matrix(scope_id).uncovered_requirements

    def list_stale_artifacts(self, scope_id: UUID) -> list[StaleArtifactView]:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            scope = self._require_scope(uow, ScopeId(scope_id))
            stale: list[StaleArtifactView] = []
            for artifact in uow.list_artifacts_by_scope(scope.id):
                for version in artifact.versions:
                    if version.freshness is Freshness.STALE:
                        stale.append(self._stale_view(artifact, version))
            return stale
        finally:
            uow.rollback()

    def get_obsolescence_impact(self, artifact_id: UUID, version_number: int) -> ObsolescenceImpactView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            artifact = self._require_artifact(uow, ArtifactId(artifact_id))
            version = artifact.find_version_by_number(version_number)
            target_ref = artifact.version_ref(version.id)
            dependents: list[StaleArtifactView] = []
            for scope_artifact in uow.list_artifacts_by_scope(artifact.scope_id):
                for candidate in scope_artifact.versions:
                    if candidate.stale_upstream_ref == target_ref:
                        dependents.append(self._stale_view(scope_artifact, candidate))
            return ObsolescenceImpactView(artifact_id=artifact.id.value, version=version_number, dependents=dependents)
        finally:
            uow.rollback()

    @staticmethod
    def _stale_view(artifact: Artifact, version: ArtifactVersion) -> StaleArtifactView:
        return StaleArtifactView(
            artifact_id=artifact.id.value,
            version_id=version.id.value,
            version_number=version.version_number,
            artifact_type=artifact.artifact_type.value,
            stale_since=version.stale_since.isoformat() if version.stale_since is not None else None,
            stale_reason=version.stale_reason,
            stale_upstream_ref=_ref_to_dict(version.stale_upstream_ref)
            if version.stale_upstream_ref is not None
            else None,
        )

    def check_scope_conformance(self, scope_id: UUID) -> ScopeConformanceView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            scope = self._require_scope(uow, ScopeId(scope_id))
            profile = uow.get_profile(scope.profile_key, scope.profile_version)
            if profile is None:
                raise RuleSetUnavailableError("artifact profile not found")
            now = self._clock.now()
            artifacts = uow.list_artifacts_by_scope(scope.id)
            missing: list[str] = []
            unapproved: list[str] = []
            for required_type in sorted(profile.required_types, key=lambda item: item.value):
                candidates = [artifact for artifact in artifacts if artifact.artifact_type is required_type]
                if not candidates:
                    missing.append(required_type.value)
                    continue
                if not any(
                    artifact.current_approved_version is not None
                    and artifact.current_approved_version.is_dependency_satisfied_at(now)
                    for artifact in candidates
                ):
                    unapproved.append(required_type.value)
            return ScopeConformanceView(
                scope_id=scope.id.value,
                profile_key=scope.profile_key,
                profile_version=scope.profile_version,
                conformant=not missing and not unapproved,
                missing_required_types=missing,
                unapproved_required_types=unapproved,
            )
        finally:
            uow.rollback()

    def seed_builtin_configuration(self) -> None:
        """Seed des définitions, profils et jeux de règles intégrés (idempotent)."""
        from ..domain.catalog import builtin_profiles, builtin_rule_sets, builtin_type_definitions

        uow = self._uow_factory.create()
        uow.begin()
        try:
            for definition in builtin_type_definitions():
                uow.save_type_definition(definition)
            for rule_set in builtin_rule_sets():
                uow.save_rule_set(rule_set)
            for profile in builtin_profiles():
                uow.save_profile(profile)
            uow.commit()
        except Exception:
            uow.rollback()
            raise

    def verify_audit_chain(self) -> bool:
        """Vérifie l'intégrité de la chaîne d'audit persistée."""
        from .audit import verify_audit_entries

        uow = self._uow_factory.create()
        uow.begin()
        try:
            return verify_audit_entries(uow.list_audit_entries())
        finally:
            uow.rollback()
