from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import Connection, Engine, Transaction, delete, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping

from ....application.audit import GENESIS_AUDIT_HASH, compute_audit_entry_hash
from ....application.dto import AuditEntry, OutboxEvent, StoredCommand
from ....application.errors import VersionConflictError
from ....domain.artifacts import ApprovalBinding, Artifact, ArtifactVersion, SpecificationScope
from ....domain.configurations import ArtifactProfile, ArtifactTypeDefinition, RuleSpec, ValidationRuleSet
from ....domain.traceability import ExternalReference, TraceLink
from ....domain.validation import (
    SemanticAdvisory,
    SemanticAdvisoryFinding,
    ValidationFinding,
    ValidationReport,
)
from ....domain.value_objects import (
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
    ExternalReferenceKind,
    FindingSeverity,
    Freshness,
    Provenance,
    SchemaVersion,
    ScopeId,
    TraceElementKind,
    TraceLinkId,
    TraceNodeRef,
    TraceNodeType,
    TraceRelation,
    ValidationOutcome,
    ValidationReportId,
)
from .tables import (
    approval_bindings,
    artifact_profiles,
    artifact_type_definitions,
    artifact_versions,
    artifacts,
    audit_log,
    external_references,
    outbox_events,
    scopes,
    sdd_commands,
    sdd_events,
    trace_elements,
    trace_links,
    validation_findings,
    validation_reports,
    validation_rule_sets,
)

_AUDIT_LOCK_KEY = 776_172_001


def _require_datetime(value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("expected datetime from database")
    return value


def _optional_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    return _require_datetime(value)


def _parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed


def _ref_to_dict(ref: ArtifactRef) -> dict[str, Any]:
    return {
        "artifact_id": str(ref.artifact_id.value),
        "version": ref.version,
        "content_hash": ref.content_hash.value,
        "schema_version": ref.schema_version.value,
    }


def _ref_from_dict(data: dict[str, Any]) -> ArtifactRef:
    return ArtifactRef(
        artifact_id=ArtifactId(UUID(str(data["artifact_id"]))),
        version=int(data["version"]),
        content_hash=ContentHash(str(data["content_hash"])),
        schema_version=SchemaVersion(int(data["schema_version"])),
    )


def _provenance_to_dict(provenance: Provenance) -> dict[str, Any]:
    return {
        "origin": provenance.origin.value,
        "actor_id": provenance.actor_id,
        "created_at": provenance.created_at.isoformat(),
        "agent_role": provenance.agent_role,
        "agent_version": provenance.agent_version,
        "invocation_id": provenance.invocation_id,
        "prompt_version": provenance.prompt_version,
        "model": provenance.model,
        "workflow_run_id": provenance.workflow_run_id,
    }


def _provenance_from_dict(data: dict[str, Any]) -> Provenance:
    return Provenance(
        origin=ActorKind(str(data["origin"])),
        actor_id=str(data["actor_id"]),
        created_at=_parse_iso(str(data["created_at"])),
        agent_role=str(data["agent_role"]) if data.get("agent_role") is not None else None,
        agent_version=str(data["agent_version"]) if data.get("agent_version") is not None else None,
        invocation_id=str(data["invocation_id"]) if data.get("invocation_id") is not None else None,
        prompt_version=str(data["prompt_version"]) if data.get("prompt_version") is not None else None,
        model=str(data["model"]) if data.get("model") is not None else None,
        workflow_run_id=str(data["workflow_run_id"]) if data.get("workflow_run_id") is not None else None,
    )


def _node_to_dict(node: TraceNodeRef) -> dict[str, Any]:
    return {
        "node_type": node.node_type.value,
        "artifact_ref": _ref_to_dict(node.artifact_ref) if node.artifact_ref is not None else None,
        "element_kind": node.element_kind.value if node.element_kind is not None else None,
        "element_key": node.element_key.value if node.element_key is not None else None,
        "external_reference_id": str(node.external_reference_id.value)
        if node.external_reference_id is not None
        else None,
    }


def _node_from_dict(data: dict[str, Any]) -> TraceNodeRef:
    from ....domain.value_objects import ElementKey

    artifact_ref_data = data.get("artifact_ref")
    external_id_data = data.get("external_reference_id")
    element_kind_data = data.get("element_kind")
    element_key_data = data.get("element_key")
    return TraceNodeRef(
        node_type=TraceNodeType(str(data["node_type"])),
        artifact_ref=_ref_from_dict(artifact_ref_data) if isinstance(artifact_ref_data, dict) else None,
        element_kind=TraceElementKind(str(element_kind_data)) if element_kind_data is not None else None,
        element_key=ElementKey(str(element_key_data)) if element_key_data is not None else None,
        external_reference_id=ExternalReferenceId(UUID(str(external_id_data)))
        if external_id_data is not None
        else None,
    )


def _advisory_to_dict(advisory: SemanticAdvisory | None) -> dict[str, Any] | None:
    if advisory is None:
        return None
    return {
        "available": advisory.available,
        "findings": [
            {"code": finding.code, "message": finding.message, "severity": finding.severity}
            for finding in advisory.findings
        ],
        "model": advisory.model,
        "prompt_version": advisory.prompt_version,
        "input_hashes": list(advisory.input_hashes),
        "notes": advisory.notes,
    }


def _advisory_from_dict(data: dict[str, Any] | None) -> SemanticAdvisory | None:
    if data is None:
        return None
    raw_findings = data.get("findings", [])
    findings: list[SemanticAdvisoryFinding] = []
    if isinstance(raw_findings, list):
        for item in raw_findings:
            if isinstance(item, dict):
                findings.append(
                    SemanticAdvisoryFinding(
                        code=str(item.get("code", "SEMANTIC")),
                        message=str(item.get("message", "")),
                        severity=str(item.get("severity", "INFO")),
                    )
                )
    hashes = data.get("input_hashes", [])
    return SemanticAdvisory(
        available=bool(data.get("available", False)),
        findings=tuple(findings),
        model=str(data["model"]) if data.get("model") is not None else None,
        prompt_version=str(data["prompt_version"]) if data.get("prompt_version") is not None else None,
        input_hashes=tuple(str(item) for item in hashes) if isinstance(hashes, list) else (),
        notes=str(data["notes"]) if data.get("notes") is not None else None,
    )


def _findings_to_list(findings: tuple[ValidationFinding, ...]) -> list[dict[str, Any]]:
    return [
        {
            "code": finding.code,
            "severity": finding.severity.value,
            "path": finding.path,
            "message": finding.message,
            "blocking": finding.blocking,
        }
        for finding in findings
    ]


def _findings_from_list(raw: Any) -> tuple[ValidationFinding, ...]:
    results: list[ValidationFinding] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                results.append(
                    ValidationFinding(
                        code=str(item["code"]),
                        severity=FindingSeverity(str(item["severity"])),
                        path=str(item["path"]),
                        message=str(item["message"]),
                        blocking=bool(item["blocking"]),
                    )
                )
    return tuple(results)


class SqlAlchemySpecificationUnitOfWork:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._conn: Connection | None = None
        self._tx: Transaction | None = None

    def begin(self) -> None:
        if self._tx is not None:
            raise RuntimeError("unit of work already begun")
        connection = self._engine.connect()
        self._conn = connection
        self._tx = connection.begin()

    def commit(self) -> None:
        if self._tx is None or self._conn is None:
            raise RuntimeError("unit of work not begun")
        tx, conn = self._tx, self._conn
        try:
            tx.commit()
        except Exception:
            if tx.is_active:
                tx.rollback()
            raise
        finally:
            conn.close()
            self._reset()

    def rollback(self) -> None:
        tx, conn = self._tx, self._conn
        self._reset()
        if tx is not None and tx.is_active:
            try:
                tx.rollback()
            finally:
                if conn is not None:
                    conn.close()
        elif conn is not None:
            conn.close()

    def _reset(self) -> None:
        self._conn = None
        self._tx = None

    @property
    def conn(self) -> Connection:
        if self._conn is None:
            raise RuntimeError("unit of work not begun")
        return self._conn

    # Scopes ---------------------------------------------------------------

    def get_scope(self, scope_id: ScopeId) -> SpecificationScope | None:
        row = self.conn.execute(select(scopes).where(scopes.c.id == scope_id.value)).mappings().first()
        return self._scope_from_row(row) if row is not None else None

    def find_scope(self, project_key: str, change_key: str) -> SpecificationScope | None:
        row = (
            self.conn.execute(
                select(scopes).where(scopes.c.project_key == project_key, scopes.c.change_key == change_key)
            )
            .mappings()
            .first()
        )
        return self._scope_from_row(row) if row is not None else None

    def save_scope(self, scope: SpecificationScope, *, created: bool) -> None:
        if created:
            self.conn.execute(
                insert(scopes).values(
                    id=scope.id.value,
                    project_key=scope.project_key,
                    change_key=scope.change_key,
                    profile_key=scope.profile_key,
                    profile_version=scope.profile_version,
                    status=scope.status,
                    trace_revision=scope.trace_revision,
                    created_at=scope.created_at,
                )
            )
            return
        self.conn.execute(
            update(scopes)
            .where(scopes.c.id == scope.id.value)
            .values(status=scope.status, trace_revision=scope.trace_revision)
        )

    @staticmethod
    def _scope_from_row(row: RowMapping) -> SpecificationScope:
        return SpecificationScope(
            id=ScopeId(UUID(str(row["id"]))),
            project_key=str(row["project_key"]),
            change_key=str(row["change_key"]),
            profile_key=str(row["profile_key"]),
            profile_version=int(row["profile_version"]),
            created_at=_require_datetime(row["created_at"]),
            status=str(row["status"]),
            trace_revision=int(row["trace_revision"]),
        )

    # Configurations -------------------------------------------------------

    def get_type_definition(
        self, artifact_type: ArtifactType, schema_version: SchemaVersion
    ) -> ArtifactTypeDefinition | None:
        row = (
            self.conn.execute(
                select(artifact_type_definitions).where(
                    artifact_type_definitions.c.artifact_type == artifact_type.value,
                    artifact_type_definitions.c.schema_version == schema_version.value,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        roles_raw = row["allowed_producer_roles"]
        upstream_raw = row["required_upstream_types"]
        return ArtifactTypeDefinition(
            artifact_type=ArtifactType(str(row["artifact_type"])),
            schema_version=SchemaVersion(int(row["schema_version"])),
            schema_json=str(row["schema_json"]),
            allowed_producer_roles=frozenset(str(item) for item in roles_raw),
            default_approval_mode=ApprovalMode(str(row["default_approval_mode"])),
            required_upstream_types=tuple(ArtifactType(str(item)) for item in upstream_raw),
            published_at=_require_datetime(row["published_at"]),
        )

    def save_type_definition(self, definition: ArtifactTypeDefinition) -> None:
        stmt = (
            pg_insert(artifact_type_definitions)
            .values(
                artifact_type=definition.artifact_type.value,
                schema_version=definition.schema_version.value,
                schema_json=definition.schema_json,
                allowed_producer_roles=sorted(definition.allowed_producer_roles),
                default_approval_mode=definition.default_approval_mode.value,
                required_upstream_types=[item.value for item in definition.required_upstream_types],
                published_at=definition.published_at,
            )
            .on_conflict_do_nothing(index_elements=["artifact_type", "schema_version"])
        )
        self.conn.execute(stmt)

    def get_profile(self, profile_key: str, version: int) -> ArtifactProfile | None:
        row = (
            self.conn.execute(
                select(artifact_profiles).where(
                    artifact_profiles.c.profile_key == profile_key,
                    artifact_profiles.c.version == version,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        required = tuple(
            (ArtifactType(str(key)), tuple(ArtifactType(str(item)) for item in value))
            for key, value in row["required_upstream"]
        )
        overrides = tuple(
            (ArtifactType(str(key)), ApprovalMode(str(value))) for key, value in row["approval_overrides"]
        )
        return ArtifactProfile(
            profile_key=str(row["profile_key"]),
            version=int(row["version"]),
            required_types=frozenset(ArtifactType(str(item)) for item in row["required_types"]),
            optional_types=frozenset(ArtifactType(str(item)) for item in row["optional_types"]),
            required_upstream=required,
            approval_overrides=overrides,
            semantic_review_required=bool(row["semantic_review_required"]),
            require_evidence=bool(row["require_evidence"]),
            rule_set_key=str(row["rule_set_key"]),
            rule_set_version=int(row["rule_set_version"]),
            published_at=_require_datetime(row["published_at"]),
        )

    def save_profile(self, profile: ArtifactProfile) -> None:
        stmt = (
            pg_insert(artifact_profiles)
            .values(
                profile_key=profile.profile_key,
                version=profile.version,
                required_types=[item.value for item in sorted(profile.required_types, key=lambda t: t.value)],
                optional_types=[item.value for item in sorted(profile.optional_types, key=lambda t: t.value)],
                required_upstream=[
                    [artifact_type.value, [upstream.value for upstream in upstreams]]
                    for artifact_type, upstreams in profile.required_upstream
                ],
                approval_overrides=[
                    [artifact_type.value, mode.value] for artifact_type, mode in profile.approval_overrides
                ],
                semantic_review_required=profile.semantic_review_required,
                require_evidence=profile.require_evidence,
                rule_set_key=profile.rule_set_key,
                rule_set_version=profile.rule_set_version,
                published_at=profile.published_at,
            )
            .on_conflict_do_nothing(index_elements=["profile_key", "version"])
        )
        self.conn.execute(stmt)

    def get_rule_set(self, rule_set_key: str, version: int) -> ValidationRuleSet | None:
        row = (
            self.conn.execute(
                select(validation_rule_sets).where(
                    validation_rule_sets.c.rule_set_key == rule_set_key,
                    validation_rule_sets.c.version == version,
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        rules: list[RuleSpec] = []
        for item in row["rules"]:
            raw_params = item.get("params", [])
            params: list[tuple[str, int | bool | str]] = []
            for pair in raw_params:
                if isinstance(pair, list | tuple) and len(pair) == 2:
                    key, value = pair
                    if isinstance(value, bool | int | str):
                        params.append((str(key), value))
            rules.append(RuleSpec(code=str(item["code"]), params=tuple(params)))
        return ValidationRuleSet(
            rule_set_key=str(row["rule_set_key"]),
            version=int(row["version"]),
            rules=tuple(rules),
            published_at=_require_datetime(row["published_at"]),
        )

    def save_rule_set(self, rule_set: ValidationRuleSet) -> None:
        rules = [{"code": rule.code, "params": [[key, value] for key, value in rule.params]} for rule in rule_set.rules]
        stmt = (
            pg_insert(validation_rule_sets)
            .values(
                rule_set_key=rule_set.rule_set_key,
                version=rule_set.version,
                rules=rules,
                published_at=rule_set.published_at,
            )
            .on_conflict_do_nothing(index_elements=["rule_set_key", "version"])
        )
        self.conn.execute(stmt)

    # Artifacts ------------------------------------------------------------

    def get_artifact(self, artifact_id: ArtifactId) -> Artifact | None:
        row = self.conn.execute(select(artifacts).where(artifacts.c.id == artifact_id.value)).mappings().first()
        if row is None:
            return None
        return self._artifact_from_row(row)

    def _artifact_from_row(self, row: RowMapping) -> Artifact:
        artifact_id = UUID(str(row["id"]))
        version_rows = (
            self.conn.execute(
                select(artifact_versions)
                .where(artifact_versions.c.artifact_id == artifact_id)
                .order_by(artifact_versions.c.version_number)
            )
            .mappings()
            .all()
        )
        versions: list[ArtifactVersion] = []
        for version_row in version_rows:
            version_id = UUID(str(version_row["id"]))
            binding_rows = (
                self.conn.execute(
                    select(approval_bindings)
                    .where(approval_bindings.c.artifact_version_id == version_id)
                    .order_by(approval_bindings.c.id)
                )
                .mappings()
                .all()
            )
            bindings = [self._binding_from_row(binding_row) for binding_row in binding_rows]
            versions.append(self._version_from_row(version_row, bindings))
        current_id_raw = row["current_approved_version_id"]
        return Artifact(
            id=ArtifactId(artifact_id),
            scope_id=ScopeId(UUID(str(row["scope_id"]))),
            artifact_type=ArtifactType(str(row["artifact_type"])),
            versions=versions,
            created_at=_require_datetime(row["created_at"]),
            updated_at=_require_datetime(row["updated_at"]),
            revision=int(row["revision"]),
            current_approved_version_id=ArtifactVersionId(UUID(str(current_id_raw)))
            if current_id_raw is not None
            else None,
        )

    @staticmethod
    def _version_from_row(row: RowMapping, bindings: list[ApprovalBinding]) -> ArtifactVersion:
        supersedes_raw = row["supersedes_version_id"]
        stale_ref_raw = row["stale_upstream_ref"]
        upstream_raw = row["upstream_refs"]
        return ArtifactVersion(
            id=ArtifactVersionId(UUID(str(row["id"]))),
            version_number=int(row["version_number"]),
            schema_version=SchemaVersion(int(row["schema_version"])),
            content_hash=ContentHash(str(row["content_hash"])),
            content_ref=str(row["content_ref"]),
            provenance=_provenance_from_dict(cast(dict[str, Any], row["provenance"])),
            status=ArtifactStatus(str(row["status"])),
            created_at=_require_datetime(row["created_at"]),
            freshness=Freshness(str(row["freshness"])),
            supersedes_version_id=ArtifactVersionId(UUID(str(supersedes_raw))) if supersedes_raw is not None else None,
            upstream_refs=tuple(_ref_from_dict(item) for item in upstream_raw),
            approval_bindings=bindings,
            latest_validation_report_id=ValidationReportId(UUID(str(row["latest_validation_report_id"])))
            if row["latest_validation_report_id"] is not None
            else None,
            validated_at=_optional_datetime(row["validated_at"]),
            approved_at=_optional_datetime(row["approved_at"]),
            superseded_at=_optional_datetime(row["superseded_at"]),
            stale_since=_optional_datetime(row["stale_since"]),
            stale_reason=str(row["stale_reason"]) if row["stale_reason"] is not None else None,
            stale_upstream_ref=_ref_from_dict(stale_ref_raw) if isinstance(stale_ref_raw, dict) else None,
        )

    @staticmethod
    def _binding_from_row(row: RowMapping) -> ApprovalBinding:
        return ApprovalBinding(
            approval_ref=str(row["approval_ref"]),
            mode=ApprovalMode(str(row["mode"])),
            decision=ApprovalDecisionOutcome(str(row["decision"])),
            content_hash=ContentHash(str(row["content_hash"])),
            schema_version=SchemaVersion(int(row["schema_version"])),
            decided_at=_require_datetime(row["decided_at"]),
            approver_id=str(row["approver_id"]) if row["approver_id"] is not None else None,
            expires_at=_optional_datetime(row["expires_at"]),
            status=ApprovalBindingStatus(str(row["status"])),
            invalidated_at=_optional_datetime(row["invalidated_at"]),
            reason=str(row["reason"]) if row["reason"] is not None else None,
        )

    def save_artifact(self, artifact: Artifact, *, expected_revision: int | None) -> None:
        if expected_revision is None:
            self.conn.execute(
                insert(artifacts).values(
                    id=artifact.id.value,
                    scope_id=artifact.scope_id.value,
                    artifact_type=artifact.artifact_type.value,
                    revision=artifact.revision,
                    current_approved_version_id=artifact.current_approved_version_id.value
                    if artifact.current_approved_version_id is not None
                    else None,
                    created_at=artifact.created_at,
                    updated_at=artifact.updated_at,
                )
            )
        else:
            result = self.conn.execute(
                update(artifacts)
                .where(artifacts.c.id == artifact.id.value, artifacts.c.revision == expected_revision)
                .values(
                    revision=artifact.revision,
                    current_approved_version_id=artifact.current_approved_version_id.value
                    if artifact.current_approved_version_id is not None
                    else None,
                    updated_at=artifact.updated_at,
                )
            )
            if result.rowcount != 1:
                raise VersionConflictError("artifact was modified concurrently")
        for version in artifact.versions:
            existing = self.conn.execute(
                select(artifact_versions.c.id).where(artifact_versions.c.id == version.id.value)
            ).first()
            values: dict[str, Any] = {
                "artifact_id": artifact.id.value,
                "version_number": version.version_number,
                "schema_version": version.schema_version.value,
                "content_hash": version.content_hash.value,
                "content_ref": version.content_ref,
                "provenance": _provenance_to_dict(version.provenance),
                "status": version.status.value,
                "freshness": version.freshness.value,
                "supersedes_version_id": version.supersedes_version_id.value
                if version.supersedes_version_id is not None
                else None,
                "upstream_refs": [_ref_to_dict(ref) for ref in version.upstream_refs],
                "latest_validation_report_id": version.latest_validation_report_id.value
                if version.latest_validation_report_id is not None
                else None,
                "created_at": version.created_at,
                "validated_at": version.validated_at,
                "approved_at": version.approved_at,
                "superseded_at": version.superseded_at,
                "stale_since": version.stale_since,
                "stale_reason": version.stale_reason,
                "stale_upstream_ref": _ref_to_dict(version.stale_upstream_ref)
                if version.stale_upstream_ref is not None
                else None,
            }
            if existing is None:
                self.conn.execute(insert(artifact_versions).values(id=version.id.value, **values))
            else:
                self.conn.execute(
                    update(artifact_versions).where(artifact_versions.c.id == version.id.value).values(**values)
                )
            self.conn.execute(
                delete(approval_bindings).where(approval_bindings.c.artifact_version_id == version.id.value)
            )
            for binding in version.approval_bindings:
                self.conn.execute(
                    insert(approval_bindings).values(
                        artifact_version_id=version.id.value,
                        approval_ref=binding.approval_ref,
                        mode=binding.mode.value,
                        decision=binding.decision.value,
                        approver_id=binding.approver_id,
                        content_hash=binding.content_hash.value,
                        schema_version=binding.schema_version.value,
                        decided_at=binding.decided_at,
                        expires_at=binding.expires_at,
                        status=binding.status.value,
                        invalidated_at=binding.invalidated_at,
                        reason=binding.reason,
                    )
                )

    def list_artifacts_by_scope(self, scope_id: ScopeId) -> list[Artifact]:
        rows = self.conn.execute(select(artifacts).where(artifacts.c.scope_id == scope_id.value)).mappings().all()
        return [self._artifact_from_row(row) for row in rows]

    def save_trace_elements(
        self, artifact_version_id: ArtifactVersionId, elements: Sequence[tuple[TraceElementKind, str]]
    ) -> None:
        self.conn.execute(
            delete(trace_elements).where(trace_elements.c.artifact_version_id == artifact_version_id.value)
        )
        for kind, key in elements:
            stmt = (
                pg_insert(trace_elements)
                .values(artifact_version_id=artifact_version_id.value, element_kind=kind.value, element_key=key)
                .on_conflict_do_nothing(index_elements=["artifact_version_id", "element_kind", "element_key"])
            )
            self.conn.execute(stmt)

    def list_trace_elements(self, artifact_version_id: ArtifactVersionId) -> list[tuple[TraceElementKind, str]]:
        rows = self.conn.execute(
            select(trace_elements.c.element_kind, trace_elements.c.element_key).where(
                trace_elements.c.artifact_version_id == artifact_version_id.value
            )
        ).all()
        return [(TraceElementKind(str(kind)), str(key)) for kind, key in rows]

    # Validation reports ---------------------------------------------------

    def save_validation_report(self, report: ValidationReport) -> None:
        version_row = self.conn.execute(
            select(artifact_versions.c.id).where(
                artifact_versions.c.artifact_id == report.target_ref.artifact_id.value,
                artifact_versions.c.version_number == report.target_ref.version,
            )
        ).first()
        version_id = UUID(str(version_row[0])) if version_row is not None else uuid4()
        self.conn.execute(
            insert(validation_reports).values(
                id=report.id.value,
                artifact_id=report.target_ref.artifact_id.value,
                artifact_version_id=version_id,
                target_ref=_ref_to_dict(report.target_ref),
                schema_version=report.schema_version.value,
                rule_set_version=report.rule_set_version,
                profile_version=report.profile_version,
                outcome=report.outcome.value,
                deterministic_findings=_findings_to_list(report.deterministic_findings),
                semantic_advisory=_advisory_to_dict(report.semantic_advisory),
                engine_version=report.engine_version,
                input_hashes=list(report.input_hashes),
                created_at=report.created_at,
            )
        )
        for position, finding in enumerate(report.deterministic_findings):
            self.conn.execute(
                insert(validation_findings).values(
                    report_id=report.id.value,
                    position=position,
                    code=finding.code,
                    severity=finding.severity.value,
                    path=finding.path,
                    message=finding.message,
                    blocking=finding.blocking,
                )
            )

    def get_validation_report(self, report_id: ValidationReportId) -> ValidationReport | None:
        row = (
            self.conn.execute(select(validation_reports).where(validation_reports.c.id == report_id.value))
            .mappings()
            .first()
        )
        if row is None:
            return None
        return ValidationReport(
            id=ValidationReportId(UUID(str(row["id"]))),
            target_ref=_ref_from_dict(cast(dict[str, Any], row["target_ref"])),
            schema_version=SchemaVersion(int(row["schema_version"])),
            rule_set_version=str(row["rule_set_version"]),
            profile_version=str(row["profile_version"]),
            outcome=ValidationOutcome(str(row["outcome"])),
            deterministic_findings=_findings_from_list(row["deterministic_findings"]),
            engine_version=str(row["engine_version"]),
            input_hashes=tuple(str(item) for item in row["input_hashes"]),
            created_at=_require_datetime(row["created_at"]),
            semantic_advisory=_advisory_from_dict(cast(dict[str, Any] | None, row["semantic_advisory"])),
        )

    # External references --------------------------------------------------

    def _external_from_row(self, row: RowMapping) -> ExternalReference:
        return ExternalReference(
            id=ExternalReferenceId(UUID(str(row["id"]))),
            scope_id=ScopeId(UUID(str(row["scope_id"]))),
            ref=ExternalRef(
                kind=ExternalReferenceKind(str(row["kind"])),
                external_id=str(row["external_id"]),
                external_version=str(row["external_version"]),
                content_hash=ContentHash(str(row["content_hash"])),
            ),
            source_context=str(row["source_context"]),
            created_at=_require_datetime(row["created_at"]),
        )

    def find_external_reference(
        self, scope_id: ScopeId, kind: Any, external_id: str, external_version: str
    ) -> ExternalReference | None:
        kind_value = kind.value if isinstance(kind, ExternalReferenceKind) else str(kind)
        row = (
            self.conn.execute(
                select(external_references).where(
                    external_references.c.scope_id == scope_id.value,
                    external_references.c.kind == kind_value,
                    external_references.c.external_id == external_id,
                    external_references.c.external_version == external_version,
                )
            )
            .mappings()
            .first()
        )
        return self._external_from_row(row) if row is not None else None

    def get_external_reference(self, external_reference_id: ExternalReferenceId) -> ExternalReference | None:
        row = (
            self.conn.execute(
                select(external_references).where(external_references.c.id == external_reference_id.value)
            )
            .mappings()
            .first()
        )
        return self._external_from_row(row) if row is not None else None

    def save_external_reference(self, reference: ExternalReference) -> None:
        self.conn.execute(
            insert(external_references).values(
                id=reference.id.value,
                scope_id=reference.scope_id.value,
                kind=reference.ref.kind.value,
                external_id=reference.ref.external_id,
                external_version=reference.ref.external_version,
                content_hash=reference.ref.content_hash.value,
                source_context=reference.source_context,
                created_at=reference.created_at,
            )
        )

    # Trace links ----------------------------------------------------------

    @staticmethod
    def _link_from_row(row: RowMapping) -> TraceLink:
        return TraceLink(
            id=TraceLinkId(UUID(str(row["id"]))),
            scope_id=ScopeId(UUID(str(row["scope_id"]))),
            from_node=_node_from_dict(cast(dict[str, Any], row["from_node"])),
            to_node=_node_from_dict(cast(dict[str, Any], row["to_node"])),
            relation=TraceRelation(str(row["relation"])),
            created_by=str(row["created_by"]),
            idempotency_key=str(row["idempotency_key"]),
            created_at=_require_datetime(row["created_at"]),
            status=str(row["status"]),
            retracted_at=_optional_datetime(row["retracted_at"]),
            retraction_reason=str(row["retraction_reason"]) if row["retraction_reason"] is not None else None,
        )

    def get_trace_link(self, link_id: TraceLinkId) -> TraceLink | None:
        row = self.conn.execute(select(trace_links).where(trace_links.c.id == link_id.value)).mappings().first()
        return self._link_from_row(row) if row is not None else None

    def find_trace_link_by_idempotency(self, scope_id: ScopeId, idempotency_key: str) -> TraceLink | None:
        row = (
            self.conn.execute(
                select(trace_links).where(
                    trace_links.c.scope_id == scope_id.value,
                    trace_links.c.idempotency_key == idempotency_key,
                )
            )
            .mappings()
            .first()
        )
        return self._link_from_row(row) if row is not None else None

    def list_trace_links_by_scope(self, scope_id: ScopeId) -> list[TraceLink]:
        rows = self.conn.execute(select(trace_links).where(trace_links.c.scope_id == scope_id.value)).mappings().all()
        return [self._link_from_row(row) for row in rows]

    def save_trace_link(self, link: TraceLink) -> None:
        existing = self.conn.execute(select(trace_links.c.id).where(trace_links.c.id == link.id.value)).first()
        values = {
            "from_node": _node_to_dict(link.from_node),
            "to_node": _node_to_dict(link.to_node),
            "relation": link.relation.value,
            "status": link.status,
            "created_by": link.created_by,
            "idempotency_key": link.idempotency_key,
            "created_at": link.created_at,
            "retracted_at": link.retracted_at,
            "retraction_reason": link.retraction_reason,
        }
        if existing is None:
            self.conn.execute(insert(trace_links).values(id=link.id.value, scope_id=link.scope_id.value, **values))
        else:
            self.conn.execute(update(trace_links).where(trace_links.c.id == link.id.value).values(**values))

    # Idempotence / events / audit ----------------------------------------

    def get_command(self, idempotency_key: str) -> StoredCommand | None:
        row = (
            self.conn.execute(select(sdd_commands).where(sdd_commands.c.idempotency_key == idempotency_key))
            .mappings()
            .first()
        )
        if row is None:
            return None
        return StoredCommand(
            idempotency_key=str(row["idempotency_key"]),
            command_type=str(row["command_type"]),
            actor_id=str(row["actor_id"]),
            payload_hash=str(row["payload_hash"]),
            result=cast(dict[str, Any], row["result"]),
            created_at=_require_datetime(row["created_at"]),
        )

    def save_command(self, command: StoredCommand) -> None:
        self.conn.execute(
            insert(sdd_commands).values(
                idempotency_key=command.idempotency_key,
                command_type=command.command_type,
                actor_id=command.actor_id,
                payload_hash=command.payload_hash,
                result=command.result,
                created_at=command.created_at,
            )
        )

    def append_event(self, event: OutboxEvent) -> None:
        values = {
            "id": event.id,
            "aggregate_type": event.aggregate_type,
            "aggregate_id": event.aggregate_id,
            "event_type": event.event_type,
            "schema_version": event.schema_version,
            "payload": event.payload,
            "occurred_at": event.occurred_at,
        }
        self.conn.execute(insert(sdd_events).values(**values))
        self.conn.execute(
            insert(outbox_events).values(
                **values,
                published_at=event.published_at,
                attempts=event.attempts,
            )
        )

    def list_events(self) -> list[OutboxEvent]:
        rows = self.conn.execute(select(outbox_events).order_by(outbox_events.c.occurred_at)).mappings().all()
        return [
            OutboxEvent(
                id=UUID(str(row["id"])),
                aggregate_type=str(row["aggregate_type"]),
                aggregate_id=UUID(str(row["aggregate_id"])),
                event_type=str(row["event_type"]),
                schema_version=str(row["schema_version"]),
                payload=cast(dict[str, Any], row["payload"]),
                occurred_at=_require_datetime(row["occurred_at"]),
                published_at=_optional_datetime(row["published_at"]),
                attempts=int(row["attempts"]),
            )
            for row in rows
        ]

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
        self.conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _AUDIT_LOCK_KEY})
        last = self.conn.execute(select(audit_log.c.entry_hash).order_by(audit_log.c.sequence.desc()).limit(1)).first()
        previous_hash = str(last[0]) if last is not None else GENESIS_AUDIT_HASH
        entry_hash = compute_audit_entry_hash(
            previous_hash=previous_hash,
            occurred_at=occurred_at,
            actor_id=actor_id,
            action=action,
            subject=subject,
            outcome=outcome,
            details=details,
        )
        entry_id = uuid4()
        sequence = self.conn.execute(
            insert(audit_log)
            .values(
                id=entry_id,
                occurred_at=occurred_at,
                actor_id=actor_id,
                action=action,
                subject=subject,
                outcome=outcome,
                details=details,
                previous_hash=previous_hash,
                entry_hash=entry_hash,
            )
            .returning(audit_log.c.sequence)
        ).scalar_one()
        return AuditEntry(
            sequence=int(sequence),
            id=entry_id,
            occurred_at=occurred_at,
            actor_id=actor_id,
            action=action,
            subject=subject,
            outcome=outcome,
            details=details,
            previous_hash=previous_hash,
            entry_hash=entry_hash,
        )

    def list_audit_entries(self) -> list[AuditEntry]:
        rows = self.conn.execute(select(audit_log).order_by(audit_log.c.sequence)).mappings().all()
        return [
            AuditEntry(
                sequence=int(row["sequence"]),
                id=UUID(str(row["id"])),
                occurred_at=_require_datetime(row["occurred_at"]),
                actor_id=str(row["actor_id"]),
                action=str(row["action"]),
                subject=str(row["subject"]),
                outcome=str(row["outcome"]),
                details=cast(dict[str, Any], row["details"]),
                previous_hash=str(row["previous_hash"]),
                entry_hash=str(row["entry_hash"]),
            )
            for row in rows
        ]


class SqlAlchemySpecificationUnitOfWorkFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self) -> SqlAlchemySpecificationUnitOfWork:
        return SqlAlchemySpecificationUnitOfWork(self._engine)
