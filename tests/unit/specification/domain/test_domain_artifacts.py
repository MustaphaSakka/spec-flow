from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from specflow.specification.domain.artifacts import ApprovalBinding, Artifact, SpecificationScope
from specflow.specification.domain.catalog import builtin_rule_sets
from specflow.specification.domain.errors import (
    InvalidTraceLinkError,
    InvalidTransitionError,
    InvalidValueError,
    InvariantViolationError,
)
from specflow.specification.domain.traceability import (
    ExternalReference,
    RequirementInput,
    TaskInput,
    TraceLink,
    compute_coverage,
    would_create_cycle,
)
from specflow.specification.domain.validation import (
    SemanticAdvisoryFinding,
    evaluate_business_rules,
    extract_trace_elements,
    find_forbidden_markup,
)
from specflow.specification.domain.value_objects import (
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
    ElementKey,
    ExternalRef,
    ExternalReferenceId,
    ExternalReferenceKind,
    Freshness,
    Provenance,
    SchemaVersion,
    ScopeId,
    TraceElementKind,
    TraceLinkId,
    TraceNodeRef,
    TraceNodeType,
    TraceRelation,
    ValidationReportId,
)
from specification_support import architecture_content, functional_content, requirement, task_content

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
SCOPE_ID = ScopeId(UUID(int=10))
ARTIFACT_ID = ArtifactId(UUID(int=11))
VERSION_ID = ArtifactVersionId(UUID(int=12))
HASH = ContentHash("sha256:" + "a" * 64)
HASH2 = ContentHash("sha256:" + "b" * 64)
PROVENANCE = Provenance(
    origin=ActorKind.AGENT,
    actor_id="spec-agent-1",
    agent_role="specification_agent",
    agent_version="1.0.0",
    invocation_id="inv-1",
    created_at=NOW,
)


def _artifact() -> Artifact:
    return Artifact.create(
        artifact_id=ARTIFACT_ID,
        scope_id=SCOPE_ID,
        artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
        version_id=VERSION_ID,
        schema_version=SchemaVersion(1),
        content_hash=HASH,
        content_ref="sha256/" + "a" * 64,
        provenance=PROVENANCE,
        created_at=NOW,
    )


def _positive_binding(content_hash: ContentHash = HASH, *, mode: ApprovalMode = ApprovalMode.HUMAN) -> ApprovalBinding:
    return ApprovalBinding(
        approval_ref="approval-1",
        mode=mode,
        decision=ApprovalDecisionOutcome.APPROVED,
        content_hash=content_hash,
        schema_version=SchemaVersion(1),
        decided_at=NOW,
        approver_id="reviewer-1" if mode is ApprovalMode.HUMAN else None,
        expires_at=NOW + timedelta(hours=1),
    )


def test_scope_validation_and_trace_revision() -> None:
    scope = SpecificationScope(
        id=SCOPE_ID, project_key="proj", change_key="chg", profile_key="minimal", profile_version=1, created_at=NOW
    )
    scope.bump_trace_revision()
    assert scope.trace_revision == 1
    with pytest.raises(InvalidValueError):
        SpecificationScope(
            id=SCOPE_ID,
            project_key="bad key",
            change_key="chg",
            profile_key="minimal",
            profile_version=1,
            created_at=NOW,
        )


def test_artifact_versions_are_immutable_and_identical_content_is_rejected() -> None:
    artifact = _artifact()
    with pytest.raises(InvariantViolationError):
        artifact.add_version(
            version_id=ArtifactVersionId(UUID(int=13)),
            schema_version=SchemaVersion(1),
            content_hash=HASH,
            content_ref="sha256/" + "a" * 64,
            provenance=PROVENANCE,
            upstream_refs=(),
            created_at=NOW,
        )
    version2 = artifact.add_version(
        version_id=ArtifactVersionId(UUID(int=14)),
        schema_version=SchemaVersion(1),
        content_hash=HASH2,
        content_ref="sha256/" + "b" * 64,
        provenance=PROVENANCE,
        upstream_refs=(),
        created_at=NOW,
    )
    assert version2.version_number == 2
    assert version2.status is ArtifactStatus.DRAFT
    assert version2.supersedes_version_id == VERSION_ID
    assert artifact.revision == 2
    with pytest.raises(InvalidValueError):
        artifact.find_version(ArtifactVersionId(UUID(int=999)))


def test_lifecycle_transitions_are_enforced() -> None:
    artifact = _artifact()
    with pytest.raises(InvalidTransitionError):
        artifact.approve(VERSION_ID, _positive_binding(), NOW)
    artifact.mark_validated(VERSION_ID, report_ref := ValidationReportId(UUID(int=20)), NOW)
    assert artifact.latest_version.status is ArtifactStatus.VALIDATED
    assert artifact.latest_version.latest_validation_report_id == report_ref
    with pytest.raises(InvalidTransitionError):
        artifact.mark_validated(VERSION_ID, report_ref, NOW)
    with pytest.raises(InvalidTransitionError):
        artifact.approve(VERSION_ID, _positive_binding(HASH2), NOW)
    assert artifact.approve(VERSION_ID, _positive_binding(), NOW) is None
    assert artifact.latest_version.status is ArtifactStatus.APPROVED
    assert artifact.current_approved_version_id == VERSION_ID


def test_new_approved_version_atomically_supersedes_previous_version() -> None:
    artifact = _artifact()
    report_ref = ValidationReportId(UUID(int=20))
    artifact.mark_validated(VERSION_ID, report_ref, NOW)
    artifact.approve(VERSION_ID, _positive_binding(), NOW)
    version2_id = ArtifactVersionId(UUID(int=30))
    artifact.add_version(
        version_id=version2_id,
        schema_version=SchemaVersion(1),
        content_hash=HASH2,
        content_ref="sha256/" + "b" * 64,
        provenance=PROVENANCE,
        upstream_refs=(),
        created_at=NOW,
    )
    # La version approuvée reste courante tant que la nouvelle n'est pas approuvée.
    assert artifact.latest_version.status is ArtifactStatus.DRAFT
    assert artifact.current_approved_version_id == VERSION_ID
    artifact.mark_validated(version2_id, report_ref, NOW)
    superseded = artifact.approve(version2_id, _positive_binding(HASH2), NOW)
    assert superseded == VERSION_ID
    assert artifact.find_version(VERSION_ID).status is ArtifactStatus.SUPERSEDED
    assert artifact.find_version(version2_id).status is ArtifactStatus.APPROVED
    assert artifact.current_approved_version_id == version2_id


def test_approval_binding_validity_expiry_revocation_and_invalidation() -> None:
    binding = _positive_binding()
    assert binding.is_valid_at(NOW) is True
    assert binding.is_valid_at(NOW + timedelta(hours=2)) is False
    expired = binding.with_status(ApprovalBindingStatus.EXPIRED, NOW, "expired")
    assert expired.status is ApprovalBindingStatus.EXPIRED
    with pytest.raises(InvalidTransitionError):
        expired.with_status(ApprovalBindingStatus.VALID, NOW, "no")
    with pytest.raises(InvalidTransitionError):
        expired.with_status(ApprovalBindingStatus.REVOKED, NOW, "different terminal")
    with pytest.raises(InvalidValueError):
        ApprovalBinding(
            approval_ref="a",
            mode=ApprovalMode.HUMAN,
            decision=ApprovalDecisionOutcome.APPROVED,
            content_hash=HASH,
            schema_version=SchemaVersion(1),
            decided_at=NOW,
            approver_id=None,
        )
    with pytest.raises(InvalidValueError):
        ApprovalBinding(
            approval_ref="a",
            mode=ApprovalMode.POLICY_AUTO,
            decision=ApprovalDecisionOutcome.APPROVED,
            content_hash=HASH,
            schema_version=SchemaVersion(1),
            decided_at=NOW,
            approver_id="should-be-none",
        )


def test_artifact_approval_invalidation_makes_version_unusable() -> None:
    artifact = _artifact()
    report_ref = ValidationReportId(UUID(int=20))
    artifact.mark_validated(VERSION_ID, report_ref, NOW)
    artifact.approve(VERSION_ID, _positive_binding(), NOW)
    version = artifact.find_version(VERSION_ID)
    assert version.approval_valid_at(NOW) is True
    invalidated = artifact.invalidate_binding(VERSION_ID, ApprovalBindingStatus.REVOKED, NOW, "revoked by reviewer")
    assert invalidated.status is ApprovalBindingStatus.REVOKED
    assert version.status is ArtifactStatus.APPROVED
    assert version.approval_valid_at(NOW) is False
    assert version.is_usable_at(NOW) is False


def test_staleness_is_derived_and_idempotent() -> None:
    artifact = _artifact()
    upstream_ref = ArtifactRef(
        artifact_id=ArtifactId(UUID(int=50)), version=1, content_hash=HASH2, schema_version=SchemaVersion(1)
    )
    assert (
        artifact.mark_version_stale(VERSION_ID, reason="upstream superseded", upstream_ref=upstream_ref, at=NOW) is True
    )
    version = artifact.find_version(VERSION_ID)
    assert version.freshness is Freshness.STALE
    assert version.status is ArtifactStatus.DRAFT
    assert version.stale_since == NOW
    assert artifact.mark_version_stale(VERSION_ID, reason="again", upstream_ref=upstream_ref, at=NOW) is False


def test_catalog_and_approval_binding_initial_state() -> None:
    binding = ApprovalBinding(
        approval_ref="policy:1",
        mode=ApprovalMode.POLICY_AUTO,
        decision=ApprovalDecisionOutcome.APPROVED,
        content_hash=HASH,
        schema_version=SchemaVersion(1),
        decided_at=NOW,
    )
    assert binding.approver_id is None
    assert binding.mode is ApprovalMode.POLICY_AUTO
    assert ActorKind.SYSTEM.value == "SYSTEM"


def test_trace_elements_extraction_and_duplicates() -> None:
    elements, errors = extract_trace_elements("FUNCTIONAL_SPECIFICATION", functional_content())
    assert errors == []
    assert [(el.kind, el.key.value) for el in elements] == [
        (TraceElementKind.REQUIREMENT, "REQ-001"),
        (TraceElementKind.ACCEPTANCE_CRITERION, "AC-001-1"),
    ]
    dup = functional_content([requirement("REQ-001"), requirement("REQ-001", "AC-001-2")])
    _elements, dup_errors = extract_trace_elements("FUNCTIONAL_SPECIFICATION", dup)
    assert any("duplicate requirement id" in error for error in dup_errors)
    arch_elements, arch_errors = extract_trace_elements("ARCHITECTURE_DOCUMENT", architecture_content())
    assert arch_errors == []
    assert arch_elements[0].kind is TraceElementKind.ARCHITECTURE_DECISION


def test_business_rules_are_deterministic() -> None:
    rule_set = builtin_rule_sets()[0]
    clean = evaluate_business_rules(
        artifact_type="FUNCTIONAL_SPECIFICATION", content=functional_content(), rule_set=rule_set
    )
    assert clean == []
    hostile = functional_content([{**requirement("REQ-001"), "statement": "<script>alert(1)</script>"}])
    findings = evaluate_business_rules(artifact_type="FUNCTIONAL_SPECIFICATION", content=hostile, rule_set=rule_set)
    assert any(finding.code == "NO_RAW_HTML" and finding.blocking for finding in findings)
    assert any(path == "$.requirements[0].statement" for path, _ in find_forbidden_markup(hostile))
    orphan_task = evaluate_business_rules(
        artifact_type="TASK", content=task_content(requirement_refs=[]), rule_set=rule_set
    )
    assert any(finding.code == "ORPHAN_TASK" for finding in orphan_task)
    chore_task = evaluate_business_rules(
        artifact_type="TASK",
        content=task_content(kind="chore", requirement_refs=[], chore_justification="CI maintenance"),
        rule_set=rule_set,
    )
    assert chore_task == []


def test_trace_link_append_only_retraction_and_cycle_detection() -> None:
    artifact_ref = ArtifactRef(ARTIFACT_ID, 1, HASH, SchemaVersion(1))
    task_ref = ArtifactRef(ArtifactId(UUID(int=60)), 1, HASH2, SchemaVersion(1))
    req_node = TraceNodeRef(
        node_type=TraceNodeType.ELEMENT,
        artifact_ref=artifact_ref,
        element_kind=TraceElementKind.REQUIREMENT,
        element_key=ElementKey("REQ-001"),
    )
    task_node = TraceNodeRef(node_type=TraceNodeType.ARTIFACT, artifact_ref=task_ref)
    link1 = TraceLink(
        id=TraceLinkId(UUID(int=70)),
        scope_id=SCOPE_ID,
        from_node=req_node,
        to_node=task_node,
        relation=TraceRelation.DECOMPOSED_INTO,
        created_by="agent-1",
        idempotency_key="link-1",
        created_at=NOW,
    )
    assert would_create_cycle([link1], link1) is False
    link2 = TraceLink(
        id=TraceLinkId(UUID(int=71)),
        scope_id=SCOPE_ID,
        from_node=task_node,
        to_node=req_node,
        relation=TraceRelation.IMPLEMENTS,
        created_by="agent-1",
        idempotency_key="link-2",
        created_at=NOW,
    )
    assert would_create_cycle([link1], link2) is True
    link1.retract(actor_id="agent-1", reason="wrong target", at=NOW)
    assert link1.status == "RETRACTED"
    assert link1.retraction_reason == "wrong target"
    with pytest.raises(InvalidTraceLinkError):
        link1.retract(actor_id="agent-1", reason="again", at=NOW)


def test_coverage_computation_detects_uncovered_and_orphan_tasks() -> None:
    spec_ref = ArtifactRef(ArtifactId(UUID(int=100)), 1, HASH, SchemaVersion(1))
    task_ref = ArtifactRef(ArtifactId(UUID(int=101)), 1, HASH2, SchemaVersion(1))
    ext_id = ExternalReferenceId(UUID(int=102))
    req_node = TraceNodeRef(
        node_type=TraceNodeType.ELEMENT,
        artifact_ref=spec_ref,
        element_kind=TraceElementKind.REQUIREMENT,
        element_key=ElementKey("REQ-001"),
    )
    task_node = TraceNodeRef(node_type=TraceNodeType.ARTIFACT, artifact_ref=task_ref)
    ext_node = TraceNodeRef(node_type=TraceNodeType.EXTERNAL_REFERENCE, external_reference_id=ext_id)
    links = [
        TraceLink(
            TraceLinkId(UUID(int=110)), SCOPE_ID, req_node, task_node, TraceRelation.DECOMPOSED_INTO, "a", "k1", NOW
        ),
        TraceLink(TraceLinkId(UUID(int=111)), SCOPE_ID, task_node, ext_node, TraceRelation.VERIFIED_BY, "a", "k2", NOW),
    ]
    external = ExternalReference(
        id=ext_id,
        scope_id=SCOPE_ID,
        ref=ExternalRef(ExternalReferenceKind.TEST, "test-1", "1", HASH2),
        source_context="quality_review",
        created_at=NOW,
    )
    report = compute_coverage(
        requirements=[RequirementInput(spec_ref, "REQ-001"), RequirementInput(spec_ref, "REQ-002")],
        tasks=[
            TaskInput(task_ref, "TASK-001"),
            TaskInput(ArtifactRef(ArtifactId(UUID(int=103)), 1, HASH, SchemaVersion(1)), "TASK-002"),
        ],
        links=links,
        external_references=[external],
        require_evidence=True,
    )
    assert report.requirements[0].covered is True
    assert report.requirements[1].covered is False
    assert report.requirements[1].gaps == ("task", "test/evidence")
    assert len(report.uncovered_requirements) == 1
    assert [task.task_key for task in report.orphan_tasks] == ["TASK-002"]


def test_semantic_advisory_models_and_constants() -> None:
    advisory = SemanticAdvisoryFinding(code="AMBIGUITY", message="Maybe ambiguous")
    assert advisory.severity == "INFO"
    assert SemanticAdvisoryFinding(code="X", message="Y", severity="WARNING").severity == "WARNING"
