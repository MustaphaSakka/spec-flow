from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from specflow.specification.application.contracts.commands import (
    AddTraceLinkCommand,
    ArtifactRefModel,
    CreateScopeCommand,
    ProposeArtifactVersionCommand,
    RecordExternalReferenceCommand,
    RequestArtifactApprovalCommand,
    RetractTraceLinkCommand,
    SubmitForValidationCommand,
    TraceNodeModel,
)
from specflow.specification.application.errors import UnauthorizedActorError, VersionConflictError
from specflow.specification.domain.configurations import ArtifactProfile
from specflow.specification.domain.errors import InvalidTraceLinkError
from specflow.specification.domain.value_objects import (
    ApprovalMode,
    ArtifactType,
    ExternalReferenceKind,
    TraceElementKind,
    TraceNodeType,
    TraceRelation,
)
from specification_support import (
    DEFAULT_SCOPE_ID,
    EngineHarness,
    admin_caller,
    caller_model,
    functional_content,
    make_engine_harness,
    requirement,
    task_content,
)
from support import FIXED_NOW

SCOPE_ID = DEFAULT_SCOPE_ID


def _profile(profile_key: str = "trace") -> ArtifactProfile:
    return ArtifactProfile(
        profile_key=profile_key,
        version=1,
        required_types=frozenset(),
        optional_types=frozenset(ArtifactType),
        required_upstream=(),
        approval_overrides=tuple((artifact_type, ApprovalMode.POLICY_AUTO) for artifact_type in ArtifactType),
        semantic_review_required=False,
        require_evidence=True,
        rule_set_key="default",
        rule_set_version=1,
        published_at=FIXED_NOW,
    )


def _setup_scope(harness: EngineHarness, *, key: str = "trace", scope_id: UUID = SCOPE_ID) -> None:
    uow = harness.factory.create()
    uow.begin()
    uow.save_profile(_profile(f"trace-{key}"))
    uow.commit()
    harness.engine.create_scope(
        CreateScopeCommand(
            scope_id=scope_id,
            project_key=f"project-{key}",
            change_key=f"change-{key}",
            profile_key=f"trace-{key}",
            profile_version=1,
            caller=admin_caller(),
            idempotency_key=f"scope-{key}",
        )
    )


def _propose_validate_approve(
    harness: EngineHarness,
    *,
    key: str,
    artifact_type: ArtifactType,
    content: dict[str, Any],
    caller: Any,
    scope_id: UUID = SCOPE_ID,
    upstream_refs: list[ArtifactRefModel] | None = None,
) -> Any:
    result = harness.engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=scope_id,
            artifact_type=artifact_type,
            schema_version=1,
            content=content,
            caller=caller,
            idempotency_key=f"propose-{key}",
            upstream_refs=upstream_refs or [],
        )
    )
    validation = harness.engine.submit_for_validation(
        SubmitForValidationCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller,
            idempotency_key=f"validate-{key}",
        )
    )
    assert validation.promoted, validation.findings
    approval = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller,
            idempotency_key=f"approve-{key}",
        )
    )
    assert approval.outcome == "APPROVED"
    return result


def _node_ref_from_result(result: Any) -> ArtifactRefModel:
    return ArtifactRefModel(
        artifact_id=result.artifact_id,
        version=result.version_number,
        content_hash=result.content_hash,
        schema_version=result.schema_version,
    )


def test_traceability_matrix_detects_uncovered_requirements_and_orphan_tasks(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _setup_scope(harness)
    spec_agent = caller_model("specification_agent")
    plan_agent = caller_model("planning_agent")
    coding_agent = caller_model("coding_agent")
    testing_agent = caller_model("testing_agent")
    quality_agent = caller_model("quality_agent")

    spec = _propose_validate_approve(
        harness,
        key="spec",
        artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
        content=functional_content([requirement("REQ-001"), requirement("REQ-002")]),
        caller=spec_agent,
    )
    task1 = _propose_validate_approve(
        harness,
        key="task1",
        artifact_type=ArtifactType.TASK,
        content=task_content("TASK-001", requirement_refs=["REQ-001"]),
        caller=plan_agent,
    )
    task2 = _propose_validate_approve(
        harness,
        key="task2",
        artifact_type=ArtifactType.TASK,
        content=task_content("TASK-002", kind="chore", requirement_refs=[], chore_justification="CI maintenance"),
        caller=plan_agent,
    )
    task3 = _propose_validate_approve(
        harness,
        key="task3",
        artifact_type=ArtifactType.TASK,
        content=task_content("TASK-003", requirement_refs=["REQ-001"]),
        caller=plan_agent,
    )
    assert task2.version_number == 1

    code_ref = harness.engine.record_external_reference(
        RecordExternalReferenceCommand(
            scope_id=SCOPE_ID,
            kind=ExternalReferenceKind.CODE_CHANGE,
            external_id="commit-abc",
            external_version="1",
            content_hash="sha256:" + "1" * 64,
            source_context="code_repository",
            caller=coding_agent,
            idempotency_key="ext-code",
        )
    )
    test_ref = harness.engine.record_external_reference(
        RecordExternalReferenceCommand(
            scope_id=SCOPE_ID,
            kind=ExternalReferenceKind.TEST,
            external_id="test-run-1",
            external_version="1",
            content_hash="sha256:" + "2" * 64,
            source_context="quality_review",
            caller=testing_agent,
            idempotency_key="ext-test",
        )
    )
    evidence_ref = harness.engine.record_external_reference(
        RecordExternalReferenceCommand(
            scope_id=SCOPE_ID,
            kind=ExternalReferenceKind.EVIDENCE,
            external_id="evidence-1",
            external_version="1",
            content_hash="sha256:" + "3" * 64,
            source_context="quality_review",
            caller=quality_agent,
            idempotency_key="ext-evidence",
        )
    )

    spec_ref = _node_ref_from_result(spec)
    task1_ref = _node_ref_from_result(task1)
    req1_node = TraceNodeModel(
        node_type=TraceNodeType.ELEMENT,
        artifact_ref=spec_ref,
        element_kind=TraceElementKind.REQUIREMENT,
        element_key="REQ-001",
    )
    task1_node = TraceNodeModel(node_type=TraceNodeType.ARTIFACT, artifact_ref=task1_ref)
    code_node = TraceNodeModel(
        node_type=TraceNodeType.EXTERNAL_REFERENCE, external_reference_id=code_ref.external_reference_id
    )
    test_node = TraceNodeModel(
        node_type=TraceNodeType.EXTERNAL_REFERENCE, external_reference_id=test_ref.external_reference_id
    )
    evidence_node = TraceNodeModel(
        node_type=TraceNodeType.EXTERNAL_REFERENCE, external_reference_id=evidence_ref.external_reference_id
    )

    link1 = harness.engine.add_trace_link(
        AddTraceLinkCommand(
            scope_id=SCOPE_ID,
            from_node=req1_node,
            to_node=task1_node,
            relation=TraceRelation.DECOMPOSED_INTO,
            caller=plan_agent,
            idempotency_key="link-req1-task1",
        )
    )
    assert link1.created is True
    replay = harness.engine.add_trace_link(
        AddTraceLinkCommand(
            scope_id=SCOPE_ID,
            from_node=req1_node,
            to_node=task1_node,
            relation=TraceRelation.DECOMPOSED_INTO,
            caller=plan_agent,
            idempotency_key="link-req1-task1",
        )
    )
    assert replay.link_id == link1.link_id
    harness.engine.add_trace_link(
        AddTraceLinkCommand(
            scope_id=SCOPE_ID,
            from_node=req1_node,
            to_node=test_node,
            relation=TraceRelation.VERIFIED_BY,
            caller=plan_agent,
            idempotency_key="link-req1-test",
        )
    )
    harness.engine.add_trace_link(
        AddTraceLinkCommand(
            scope_id=SCOPE_ID,
            from_node=task1_node,
            to_node=code_node,
            relation=TraceRelation.IMPLEMENTED_BY,
            caller=plan_agent,
            idempotency_key="link-task1-code",
        )
    )
    harness.engine.add_trace_link(
        AddTraceLinkCommand(
            scope_id=SCOPE_ID,
            from_node=test_node,
            to_node=evidence_node,
            relation=TraceRelation.EVIDENCED_BY,
            caller=plan_agent,
            idempotency_key="link-test-evidence",
        )
    )

    matrix = harness.engine.get_traceability_matrix(SCOPE_ID)
    by_key = {item.requirement_key: item for item in matrix.requirements}
    assert by_key["REQ-001"].covered is True
    assert by_key["REQ-001"].has_task is True
    assert by_key["REQ-001"].has_evidence is True
    assert by_key["REQ-002"].covered is False
    assert set(by_key["REQ-002"].gaps) == {"task", "test/evidence"}
    assert [item.requirement_key for item in matrix.uncovered_requirements] == ["REQ-002"]
    orphan_keys = {item.task_key for item in matrix.orphan_tasks}
    assert orphan_keys == {"TASK-003"}
    assert [item.requirement_key for item in harness.engine.list_uncovered_requirements(SCOPE_ID)] == ["REQ-002"]

    # Cross-scope link is refused.
    other_scope = UUID("30000000-0000-0000-0000-000000000001")
    _setup_scope(harness, key="other", scope_id=other_scope)
    other_spec = _propose_validate_approve(
        harness,
        key="other-spec",
        artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
        content=functional_content(),
        caller=spec_agent,
        scope_id=other_scope,
    )
    foreign_node = TraceNodeModel(node_type=TraceNodeType.ARTIFACT, artifact_ref=_node_ref_from_result(other_spec))
    with pytest.raises(InvalidTraceLinkError):
        harness.engine.add_trace_link(
            AddTraceLinkCommand(
                scope_id=SCOPE_ID,
                from_node=req1_node,
                to_node=foreign_node,
                relation=TraceRelation.DERIVES_FROM,
                caller=plan_agent,
                idempotency_key="link-cross-scope",
            )
        )

    # Cycle: reverse edge task1 -> requirement element already reachable.
    with pytest.raises(InvalidTraceLinkError):
        harness.engine.add_trace_link(
            AddTraceLinkCommand(
                scope_id=SCOPE_ID,
                from_node=task1_node,
                to_node=req1_node,
                relation=TraceRelation.IMPLEMENTS,
                caller=plan_agent,
                idempotency_key="link-cycle",
            )
        )

    # Retraction is authorized for the creator only and impacts coverage.
    with pytest.raises(UnauthorizedActorError):
        harness.engine.retract_trace_link(
            RetractTraceLinkCommand(
                link_id=link1.link_id,
                reason="not mine",
                caller=caller_model("quality_agent"),
                idempotency_key="retract-unauthorised",
            )
        )
    retracted = harness.engine.retract_trace_link(
        RetractTraceLinkCommand(
            link_id=link1.link_id,
            reason="wrong task link",
            caller=plan_agent,
            idempotency_key="retract-1",
        )
    )
    assert retracted.status == "RETRACTED"
    matrix_after = harness.engine.get_traceability_matrix(SCOPE_ID)
    by_key_after = {item.requirement_key: item for item in matrix_after.requirements}
    assert by_key_after["REQ-001"].covered is False
    assert "task" in by_key_after["REQ-001"].gaps
    assert "TASK-001" in {item.task_key for item in matrix_after.orphan_tasks}
    assert any(entry.action == "trace.link.retracted" for entry in harness.factory.state.audit)
    assert harness.engine.verify_audit_chain() is True

    # External reference identity conflict is rejected.
    with pytest.raises(VersionConflictError):
        harness.engine.record_external_reference(
            RecordExternalReferenceCommand(
                scope_id=SCOPE_ID,
                kind=ExternalReferenceKind.CODE_CHANGE,
                external_id="commit-abc",
                external_version="1",
                content_hash="sha256:" + "f" * 64,
                source_context="code_repository",
                caller=coding_agent,
                idempotency_key="ext-code-conflict",
            )
        )
    # TASK-003 ref unused variable check.
    assert task3.artifact_id is not None
