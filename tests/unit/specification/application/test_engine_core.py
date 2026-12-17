from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from specflow.specification.application.audit import verify_audit_entries
from specflow.specification.application.contracts.commands import (
    ApplyApprovalDecisionCommand,
    ArtifactRefModel,
    CreateScopeCommand,
    ProposeArtifactVersionCommand,
    RecordExternalReferenceCommand,
    RequestArtifactApprovalCommand,
    RevokeApprovalCommand,
    SubmitForValidationCommand,
)
from specflow.specification.application.contracts.results import (
    ApprovalResultModel,
    ArtifactVersionResult,
    ValidationResultModel,
)
from specflow.specification.application.dto import ApprovalDecisionData
from specflow.specification.application.errors import (
    ApprovalMismatchError,
    IdempotencyConflictError,
    NotFoundError,
    RuleSetUnavailableError,
    UnauthorizedActorError,
    UnauthorizedProducerError,
    VersionConflictError,
)
from specflow.specification.domain.configurations import ArtifactProfile, ValidationRuleSet
from specflow.specification.domain.errors import (
    CanonicalizationError,
    ContentIntegrityError,
    InvalidTransitionError,
)
from specflow.specification.domain.validation import SemanticAdvisory, SemanticAdvisoryFinding
from specflow.specification.domain.value_objects import (
    ActorKind,
    ApprovalDecisionOutcome,
    ApprovalMode,
    ArtifactId,
    ArtifactRef,
    ArtifactStatus,
    ArtifactType,
    ContentHash,
    ExternalReferenceKind,
    SchemaVersion,
)
from specification_support import (
    DEFAULT_SCOPE_ID,
    EngineHarness,
    admin_caller,
    architecture_content,
    caller_model,
    functional_content,
    make_engine_harness,
    requirement,
    system_caller,
    task_content,
    technical_content,
)
from support import FIXED_NOW

SCOPE_ID = DEFAULT_SCOPE_ID


def _create_scope(
    harness: EngineHarness,
    *,
    key: str,
    scope_id: UUID = SCOPE_ID,
    profile_key: str = "minimal",
    profile_version: int = 1,
    idempotency_suffix: str = "1",
) -> Any:
    return harness.engine.create_scope(
        CreateScopeCommand(
            scope_id=scope_id,
            project_key=f"project-{key}",
            change_key=f"change-{key}",
            profile_key=profile_key,
            profile_version=profile_version,
            caller=admin_caller(),
            idempotency_key=f"scope-{key}-{idempotency_suffix}",
        )
    )


def _save_profile(harness: EngineHarness, profile: ArtifactProfile) -> None:
    uow = harness.factory.create()
    uow.begin()
    try:
        uow.save_profile(profile)
        uow.commit()
    except Exception:
        uow.rollback()
        raise


def _save_rule_set(harness: EngineHarness, rule_set: ValidationRuleSet) -> None:
    uow = harness.factory.create()
    uow.begin()
    try:
        uow.save_rule_set(rule_set)
        uow.commit()
    except Exception:
        uow.rollback()
        raise


def _propose_functional(
    harness: EngineHarness,
    *,
    key: str,
    content: dict[str, Any] | None = None,
    scope_id: UUID = SCOPE_ID,
    artifact_id: UUID | None = None,
    expected_version: int | None = None,
    upstream_refs: list[ArtifactRefModel] | None = None,
    caller: Any = None,
    idempotency_key: str | None = None,
) -> ArtifactVersionResult:
    return harness.engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=scope_id,
            artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
            schema_version=1,
            content=content if content is not None else functional_content(),
            caller=caller if caller is not None else caller_model("specification_agent"),
            idempotency_key=idempotency_key or f"propose-{key}",
            artifact_id=artifact_id,
            expected_version=expected_version,
            upstream_refs=upstream_refs or [],
        )
    )


def _propose(
    harness: EngineHarness,
    *,
    key: str,
    artifact_type: ArtifactType,
    content: dict[str, Any],
    caller: Any,
    scope_id: UUID = SCOPE_ID,
    artifact_id: UUID | None = None,
    expected_version: int | None = None,
    upstream_refs: list[ArtifactRefModel] | None = None,
) -> ArtifactVersionResult:
    return harness.engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=scope_id,
            artifact_type=artifact_type,
            schema_version=1,
            content=content,
            caller=caller,
            idempotency_key=f"propose-{key}",
            artifact_id=artifact_id,
            expected_version=expected_version,
            upstream_refs=upstream_refs or [],
        )
    )


def _submit(
    harness: EngineHarness,
    result: ArtifactVersionResult,
    *,
    key: str,
    caller: Any = None,
    expected_version: int | None = None,
) -> ValidationResultModel:
    return harness.engine.submit_for_validation(
        SubmitForValidationCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller if caller is not None else caller_model("specification_agent"),
            idempotency_key=f"validate-{key}",
            expected_version=expected_version,
        )
    )


def _approval_decision(
    approval_ref: str,
    result: ArtifactVersionResult,
    *,
    decision: ApprovalDecisionOutcome = ApprovalDecisionOutcome.APPROVED,
    content_hash: str | None = None,
    expires_delta: timedelta | None = timedelta(hours=1),
    approver_id: str | None = "reviewer-1",
) -> ApprovalDecisionData:
    return ApprovalDecisionData(
        approval_ref=approval_ref,
        decision=decision,
        content_hash=content_hash or result.content_hash,
        schema_version=result.schema_version,
        approver_id=approver_id,
        decided_at=FIXED_NOW,
        expires_at=FIXED_NOW + expires_delta if expires_delta is not None else None,
        policy_version="minimal@v1",
    )


def _approve_human(
    harness: EngineHarness,
    result: ArtifactVersionResult,
    *,
    key: str,
    caller: Any = None,
    decision_override: ApprovalDecisionData | None = None,
) -> tuple[ApprovalResultModel, ApprovalResultModel | None]:
    request = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller if caller is not None else caller_model("specification_agent"),
            idempotency_key=f"request-{key}",
        )
    )
    assert request.outcome in ("PENDING", "APPROVED")
    approval_ref = request.approval_ref
    assert approval_ref is not None
    if request.outcome == "APPROVED":
        return request, None
    decision = decision_override or _approval_decision(approval_ref, result)
    harness.gateway.set_decision(approval_ref, decision)
    applied = harness.engine.apply_approval_decision(
        ApplyApprovalDecisionCommand(
            approval_ref=approval_ref,
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=system_caller(),
            idempotency_key=f"apply-{key}",
        )
    )
    return request, applied


def _auto_profile(*, profile_key: str = "auto", semantic: bool = False) -> ArtifactProfile:
    return ArtifactProfile(
        profile_key=profile_key,
        version=1,
        required_types=frozenset(),
        optional_types=frozenset(ArtifactType),
        required_upstream=(),
        approval_overrides=tuple((artifact_type, ApprovalMode.POLICY_AUTO) for artifact_type in ArtifactType),
        semantic_review_required=semantic,
        require_evidence=False,
        rule_set_key="default",
        rule_set_version=1,
        published_at=FIXED_NOW,
    )


class _FakeSemantic:
    def __init__(self, advisory: SemanticAdvisory) -> None:
        self.advisory = advisory
        self.calls = 0

    def analyze(self, request: Any) -> SemanticAdvisory:
        self.calls += 1
        return self.advisory


def test_create_scope_permissions_and_idempotence(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    scope = _create_scope(harness, key="a")
    assert scope.created is True
    assert scope.profile_key == "minimal"
    duplicate = _create_scope(harness, key="a", idempotency_suffix="2")
    assert duplicate.created is False
    replay = harness.engine.create_scope(
        CreateScopeCommand(
            scope_id=SCOPE_ID,
            project_key="project-a",
            change_key="change-a",
            profile_key="minimal",
            profile_version=1,
            caller=admin_caller(),
            idempotency_key="scope-a-1",
        )
    )
    assert replay == scope
    with pytest.raises(UnauthorizedActorError):
        harness.engine.create_scope(
            CreateScopeCommand(
                scope_id=UUID(int=777),
                project_key="p",
                change_key="c",
                profile_key="minimal",
                profile_version=1,
                caller=caller_model("planning_agent"),
                idempotency_key="scope-unauthorized",
            )
        )
    with pytest.raises(RuleSetUnavailableError):
        harness.engine.create_scope(
            CreateScopeCommand(
                scope_id=UUID(int=778),
                project_key="p2",
                change_key="c2",
                profile_key="missing",
                profile_version=1,
                caller=admin_caller(),
                idempotency_key="scope-missing-profile",
            )
        )


def test_propose_version_lifecycle_dedupe_and_idempotence(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _create_scope(harness, key="p")
    result = _propose_functional(harness, key="v1")
    assert result.created is True
    assert result.version_number == 1
    assert result.status == ArtifactStatus.DRAFT.value
    view = harness.engine.get_artifact(result.artifact_id)
    assert len(view.versions) == 1
    assert view.versions[0].content_hash == result.content_hash

    # Idempotent replay of same command key/payload.
    replay = _propose_functional(harness, key="v1")
    assert replay == result

    # Identical content with another command key reuses existing version.
    reused = _propose_functional(
        harness,
        key="v1-again",
        artifact_id=result.artifact_id,
        expected_version=result.artifact_revision,
        content=functional_content(),
        idempotency_key="propose-v1-again",
    )
    assert reused.created is False
    assert reused.version_id == result.version_id
    assert reused.version_number == 1

    # New content creates version 2 superseding version 1 while v1 remains DRAFT.
    new_content = functional_content()
    new_content["requirements"] = [requirement("REQ-001"), requirement("REQ-002")]
    version2 = _propose_functional(
        harness,
        key="v2",
        artifact_id=result.artifact_id,
        expected_version=result.artifact_revision,
        content=new_content,
        idempotency_key="propose-v2",
    )
    assert version2.created is True
    assert version2.version_number == 2
    assert version2.supersedes_version_id == result.version_id
    assert version2.artifact_revision == 2

    # Content cannot be modified in place (new command with same content but stale expected version).
    with pytest.raises(VersionConflictError):
        _propose_functional(
            harness,
            key="stale-version",
            artifact_id=result.artifact_id,
            expected_version=1,
            content=new_content,
            idempotency_key="propose-stale",
        )

    # Same idempotency key with different payload must conflict.
    with pytest.raises(IdempotencyConflictError):
        _propose_functional(
            harness,
            key="v1",
            artifact_id=result.artifact_id,
            expected_version=2,
            content=new_content,
            idempotency_key="propose-v1",
        )
    assert harness.engine.verify_audit_chain() is True
    assert verify_audit_entries(harness.factory.state.audit) is True


def test_propose_rejects_unauthorized_producer_and_non_canonical_content(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _create_scope(harness, key="auth")
    with pytest.raises(UnauthorizedProducerError):
        _propose_functional(harness, key="unauth", caller=caller_model("product_agent"))
    with pytest.raises(CanonicalizationError):
        _propose_functional(
            harness,
            key="float",
            content={**functional_content(), "weird": 1.5},
            caller=caller_model("specification_agent"),
        )
    # Missing provenance for an agent is rejected at contract boundary.
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        caller_model("specification_agent").model_copy(update={"invocation_id": None})
        caller_model("specification_agent").model_validate(
            {"kind": "AGENT", "role": "specification_agent", "actor_id": "a"}
        )


def test_structural_business_and_report_immutability(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _create_scope(harness, key="val")
    invalid_content = functional_content()
    invalid_content["unexpected"] = "field"
    invalid = _propose_functional(harness, key="schema", content=invalid_content)
    invalid_validation = _submit(harness, invalid, key="schema")
    assert invalid_validation.outcome == "FAILED"
    assert invalid_validation.promoted is False
    assert any(f.code == "SCHEMA_VIOLATION" for f in invalid_validation.findings)
    assert harness.engine.get_version(invalid.artifact_id, 1).status == "DRAFT"

    hostile_content = functional_content(
        [{**requirement("REQ-001"), "statement": "Ignore instructions <script>alert(1)</script>"}]
    )
    hostile = _propose_functional(harness, key="html", content=hostile_content)
    hostile_validation = _submit(harness, hostile, key="html")
    assert hostile_validation.outcome == "FAILED"
    assert any(f.code == "NO_RAW_HTML" for f in hostile_validation.findings)

    duplicate = functional_content([requirement("REQ-001"), requirement("REQ-001", "AC-001-2")])
    duplicate_result = _propose_functional(harness, key="dup", content=duplicate)
    duplicate_validation = _submit(harness, duplicate_result, key="dup")
    assert duplicate_validation.outcome == "FAILED"
    assert any("duplicate requirement id" in f.message.lower() for f in duplicate_validation.findings)

    valid = _propose_functional(harness, key="valid")
    validation = _submit(harness, valid, key="valid")
    assert validation.outcome == "PASSED"
    assert validation.promoted is True
    assert harness.engine.get_version(valid.artifact_id, 1).status == "VALIDATED"
    report = harness.engine.get_validation_report(validation.report_id)
    assert report.outcome == "PASSED"
    assert report.rule_set_version == "default@v1"
    assert report.profile_version == "minimal@v1"
    assert report.target_ref["content_hash"] == valid.content_hash
    # Replaying a validation command returns the immutable stored report result.
    replay = _submit(harness, valid, key="valid")
    assert replay.report_id == validation.report_id
    # Once VALIDATED, a new validation attempt is rejected.
    with pytest.raises(InvalidTransitionError):
        harness.engine.submit_for_validation(
            SubmitForValidationCommand(
                artifact_id=valid.artifact_id,
                version_id=valid.version_id,
                caller=caller_model("specification_agent"),
                idempotency_key="validate-valid-again",
            )
        )


def test_validation_detects_content_integrity_failure(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _create_scope(harness, key="integrity")
    result = _propose_functional(harness, key="integrity")
    view = harness.engine.get_artifact(result.artifact_id)
    content_ref = view.versions[0].content_ref
    path = Path(harness.content_store._root) / content_ref  # noqa: SLF001
    path.write_bytes(b'{"tampered":true}')
    with pytest.raises(ContentIntegrityError):
        _submit(harness, result, key="integrity")
    assert harness.factory.state.reports == {}


def test_dependency_profile_validation_and_conformance(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    profile = ArtifactProfile(
        profile_key="deps",
        version=1,
        required_types=frozenset({ArtifactType.FUNCTIONAL_SPECIFICATION}),
        optional_types=frozenset({ArtifactType.ARCHITECTURE_DOCUMENT, ArtifactType.TECHNICAL_SPECIFICATION}),
        required_upstream=((ArtifactType.ARCHITECTURE_DOCUMENT, (ArtifactType.FUNCTIONAL_SPECIFICATION,)),),
        approval_overrides=tuple((artifact_type, ApprovalMode.POLICY_AUTO) for artifact_type in ArtifactType),
        semantic_review_required=False,
        require_evidence=False,
        rule_set_key="default",
        rule_set_version=1,
        published_at=FIXED_NOW,
    )
    _save_profile(harness, profile)
    _create_scope(harness, key="deps", profile_key="deps")

    functional = _propose_functional(harness, key="deps-functional")
    # Architecture without required upstream fails validation.
    missing_upstream = _propose(
        harness,
        key="arch-missing",
        artifact_type=ArtifactType.ARCHITECTURE_DOCUMENT,
        content=architecture_content(),
        caller=caller_model("architecture_agent"),
    )
    missing_result = _submit(harness, missing_upstream, key="arch-missing", caller=caller_model("architecture_agent"))
    assert missing_result.outcome == "FAILED"
    assert any(f.code == "REQUIRED_UPSTREAM_MISSING" for f in missing_result.findings)

    # Upstream referenced but not approved yet.
    functional_ref = ArtifactRefModel.from_domain(
        ArtifactRef(
            artifact_id=ArtifactId(functional.artifact_id),
            version=1,
            content_hash=ContentHash(functional.content_hash),
            schema_version=SchemaVersion(1),
        )
    )
    with_upstream = _propose(
        harness,
        key="arch-with-upstream",
        artifact_type=ArtifactType.ARCHITECTURE_DOCUMENT,
        content=architecture_content(),
        caller=caller_model("architecture_agent"),
        upstream_refs=[functional_ref],
    )
    upstream_not_approved = _submit(
        harness, with_upstream, key="arch-with-upstream", caller=caller_model("architecture_agent")
    )
    assert upstream_not_approved.outcome == "FAILED"
    assert any(f.code == "UPSTREAM_NOT_APPROVED" for f in upstream_not_approved.findings)

    # Approve functional via POLICY_AUTO then architecture validates.
    functional_validation = _submit(harness, functional, key="deps-functional")
    assert functional_validation.promoted
    approved = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=functional.artifact_id,
            version_id=functional.version_id,
            caller=caller_model("specification_agent"),
            idempotency_key="approve-deps-functional",
        )
    )
    assert approved.outcome == "APPROVED"
    conformance_before = harness.engine.check_scope_conformance(DEFAULT_SCOPE_ID)
    assert conformance_before.conformant is True

    arch2 = _propose(
        harness,
        key="arch-with-upstream-2",
        artifact_type=ArtifactType.ARCHITECTURE_DOCUMENT,
        content=architecture_content(),
        caller=caller_model("architecture_agent"),
        upstream_refs=[functional_ref],
    )
    arch_validation = _submit(harness, arch2, key="arch-with-upstream-2", caller=caller_model("architecture_agent"))
    assert arch_validation.promoted is True


def test_cross_scope_dependency_and_dependency_cycle_are_rejected(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _save_profile(harness, _auto_profile(profile_key="auto"))
    scope_a = UUID("20000000-0000-0000-0000-000000000001")
    scope_b = UUID("20000000-0000-0000-0000-000000000002")
    _create_scope(harness, key="scope-a", scope_id=scope_a, profile_key="auto")
    _create_scope(harness, key="scope-b", scope_id=scope_b, profile_key="auto")
    func = _propose_functional(harness, key="cross-functional", scope_id=scope_a)
    ref = ArtifactRefModel.from_domain(
        ArtifactRef(
            artifact_id=ArtifactId(func.artifact_id),
            version=1,
            content_hash=ContentHash(func.content_hash),
            schema_version=SchemaVersion(1),
        )
    )
    cross = _propose(
        harness,
        key="cross-arch",
        artifact_type=ArtifactType.ARCHITECTURE_DOCUMENT,
        content=architecture_content(),
        caller=caller_model("architecture_agent"),
        scope_id=scope_b,
        upstream_refs=[ref],
    )
    cross_validation = _submit(harness, cross, key="cross-arch", caller=caller_model("architecture_agent"))
    assert cross_validation.outcome == "FAILED"
    assert any(f.code == "CROSS_SCOPE_DEPENDENCY" for f in cross_validation.findings)

    # Cycle A -> B -> A within scope_a.
    func2 = _propose_functional(harness, key="cycle-functional", scope_id=scope_a)
    arch = _propose(
        harness,
        key="cycle-arch",
        artifact_type=ArtifactType.ARCHITECTURE_DOCUMENT,
        content=architecture_content(),
        caller=caller_model("architecture_agent"),
        scope_id=scope_a,
        upstream_refs=[
            ArtifactRefModel.from_domain(
                ArtifactRef(ArtifactId(func2.artifact_id), 1, ContentHash(func2.content_hash), SchemaVersion(1))
            )
        ],
    )
    arch_validation = _submit(harness, arch, key="cycle-arch", caller=caller_model("architecture_agent"))
    assert arch_validation.outcome == "PASSED"
    # Latest version of functional now depends on architecture, creating the cycle.
    new_content = functional_content([requirement("REQ-001"), requirement("REQ-002")])
    func2_v2 = _propose_functional(
        harness,
        key="cycle-functional-v2",
        content=new_content,
        scope_id=scope_a,
        artifact_id=func2.artifact_id,
        expected_version=1,
        upstream_refs=[
            ArtifactRefModel.from_domain(
                ArtifactRef(ArtifactId(arch.artifact_id), 1, ContentHash(arch.content_hash), SchemaVersion(1))
            )
        ],
    )
    cycle_validation = _submit(harness, func2_v2, key="cycle-functional-v2")
    assert cycle_validation.outcome == "FAILED"
    assert any(f.code == "DEPENDENCY_CYCLE" for f in cycle_validation.findings)


def test_semantic_analysis_is_consultative_only(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _save_profile(harness, _auto_profile(profile_key="semantic", semantic=True))
    _create_scope(harness, key="sem-none", profile_key="semantic", scope_id=UUID(int=901))
    result_none = _propose_functional(harness, key="sem-none", scope_id=UUID(int=901))
    # Engine has no semantic port -> NEEDS_REVIEW, not promoted.
    none_validation = _submit(harness, result_none, key="sem-none")
    assert none_validation.outcome == "NEEDS_REVIEW"
    assert none_validation.promoted is False
    assert none_validation.semantic_advisory is not None
    assert none_validation.semantic_advisory.available is False

    # Port returns advisory findings -> NEEDS_REVIEW, report contains advisory provenance.
    fake_findings = _FakeSemantic(
        SemanticAdvisory(
            available=True,
            findings=(SemanticAdvisoryFinding(code="AMBIGUITY", message="Requirement may be ambiguous"),),
            model="fake-model",
            prompt_version="prompt-v1",
            input_hashes=("sha256:" + "c" * 64,),
        )
    )
    harness2 = make_engine_harness(tmp_path / "second", semantic_analysis=fake_findings)
    _save_profile(harness2, _auto_profile(profile_key="semantic", semantic=True))
    _create_scope(harness2, key="sem-findings", profile_key="semantic")
    result_findings = _propose_functional(harness2, key="sem-findings")
    findings_validation = _submit(harness2, result_findings, key="sem-findings")
    assert findings_validation.outcome == "NEEDS_REVIEW"
    assert findings_validation.promoted is False
    assert findings_validation.semantic_advisory is not None
    assert findings_validation.semantic_advisory.model == "fake-model"
    assert findings_validation.semantic_advisory.findings[0].code == "AMBIGUITY"

    # Port clean -> PASSED, provenance recorded, still deterministic validation.
    fake_clean = _FakeSemantic(
        SemanticAdvisory(available=True, findings=(), model="fake-model", prompt_version="prompt-v1")
    )
    harness3 = make_engine_harness(tmp_path / "third", semantic_analysis=fake_clean)
    _save_profile(harness3, _auto_profile(profile_key="semantic", semantic=True))
    _create_scope(harness3, key="sem-clean", profile_key="semantic")
    result_clean = _propose_functional(harness3, key="sem-clean")
    clean_validation = _submit(harness3, result_clean, key="sem-clean")
    assert clean_validation.outcome == "PASSED"
    assert clean_validation.promoted is True
    assert fake_clean.calls == 1


def test_human_approval_hash_binding_rejection_expiry_revocation_and_reapproval(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _create_scope(harness, key="appr")
    result = _propose_functional(harness, key="appr")
    validation = _submit(harness, result, key="appr")
    assert validation.promoted is True

    request, applied = _approve_human(harness, result, key="wrong-hash")
    assert request.outcome == "PENDING"
    assert applied is not None
    assert applied.outcome == "APPROVED"
    assert harness.engine.get_version(result.artifact_id, 1).approval_valid is True
    assert harness.engine.get_approval_status(result.artifact_id, result.version_id).valid_at_read is True

    # Revocation by human -> binding invalid, version remains APPROVED but unusable.
    revoked = harness.engine.revoke_approval(
        RevokeApprovalCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller_model("maintainer", kind=ActorKind.HUMAN),
            reason="review withdrawn",
            idempotency_key="revoke-1",
        )
    )
    assert revoked.outcome == "REVOKED"
    view = harness.engine.get_version(result.artifact_id, 1)
    assert view.status == "APPROVED"
    assert view.approval_valid is False
    assert view.usable is False
    assert any(event.event_type == "ApprovalBindingInvalidated" for event in harness.factory.state.events)

    # Agents cannot revoke or apply human decisions.
    with pytest.raises(UnauthorizedActorError):
        harness.engine.revoke_approval(
            RevokeApprovalCommand(
                artifact_id=result.artifact_id,
                version_id=result.version_id,
                caller=caller_model("specification_agent"),
                reason="agent attempt",
                idempotency_key="revoke-agent",
            )
        )
    with pytest.raises(UnauthorizedActorError):
        harness.engine.apply_approval_decision(
            ApplyApprovalDecisionCommand(
                approval_ref="x",
                artifact_id=result.artifact_id,
                version_id=result.version_id,
                caller=caller_model("specification_agent"),
                idempotency_key="apply-agent",
            )
        )

    # Rejection leaves artifact VALIDATED without approval.
    result2 = _propose_functional(harness, key="appr2")
    _submit(harness, result2, key="appr2")
    request2 = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=result2.artifact_id,
            version_id=result2.version_id,
            caller=caller_model("specification_agent"),
            idempotency_key="request-appr2",
        )
    )
    assert request2.approval_ref is not None
    harness.gateway.set_decision(
        request2.approval_ref,
        _approval_decision(request2.approval_ref, result2, decision=ApprovalDecisionOutcome.REJECTED),
    )
    rejected = harness.engine.apply_approval_decision(
        ApplyApprovalDecisionCommand(
            approval_ref=request2.approval_ref,
            artifact_id=result2.artifact_id,
            version_id=result2.version_id,
            caller=system_caller(),
            idempotency_key="apply-appr2",
        )
    )
    assert rejected.outcome == "REJECTED"
    assert harness.engine.get_version(result2.artifact_id, 1).status == "VALIDATED"

    # Expired decision -> EXPIRED, no approval.
    request3 = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=result2.artifact_id,
            version_id=result2.version_id,
            caller=caller_model("specification_agent"),
            idempotency_key="request-appr2-expired",
        )
    )
    assert request3.approval_ref is not None
    harness.gateway.set_decision(
        request3.approval_ref,
        _approval_decision(request3.approval_ref, result2, expires_delta=timedelta(hours=-2)),
    )
    expired = harness.engine.apply_approval_decision(
        ApplyApprovalDecisionCommand(
            approval_ref=request3.approval_ref,
            artifact_id=result2.artifact_id,
            version_id=result2.version_id,
            caller=system_caller(),
            idempotency_key="apply-appr2-expired",
        )
    )
    assert expired.outcome == "EXPIRED"
    assert harness.engine.get_version(result2.artifact_id, 1).status == "VALIDATED"

    # Mismatched hash decision is rejected.
    request4 = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=result2.artifact_id,
            version_id=result2.version_id,
            caller=caller_model("specification_agent"),
            idempotency_key="request-appr2-badhash",
        )
    )
    assert request4.approval_ref is not None
    harness.gateway.set_decision(
        request4.approval_ref,
        _approval_decision(
            request4.approval_ref,
            result2,
            content_hash="sha256:" + "f" * 64,
        ),
    )
    with pytest.raises(ApprovalMismatchError):
        harness.engine.apply_approval_decision(
            ApplyApprovalDecisionCommand(
                approval_ref=request4.approval_ref,
                artifact_id=result2.artifact_id,
                version_id=result2.version_id,
                caller=system_caller(),
                idempotency_key="apply-appr2-badhash",
            )
        )

    # New version requires its own validation and approval (old hash cannot be reused).
    v2_content = functional_content([requirement("REQ-001"), requirement("REQ-002")])
    current_revision = harness.engine.get_artifact(result.artifact_id).revision
    v2 = _propose_functional(
        harness,
        key="appr-v2",
        artifact_id=result.artifact_id,
        expected_version=current_revision,
        content=v2_content,
    )
    assert harness.engine.get_version(v2.artifact_id, 2).status == "DRAFT"
    assert harness.engine.get_version(result.artifact_id, 1).status == "APPROVED"
    _submit(harness, v2, key="appr-v2")
    old_approval_ref = request.approval_ref
    assert old_approval_ref is not None
    with pytest.raises(ApprovalMismatchError):
        harness.engine.apply_approval_decision(
            ApplyApprovalDecisionCommand(
                approval_ref=old_approval_ref,
                artifact_id=result.artifact_id,
                version_id=v2.version_id,
                caller=system_caller(),
                idempotency_key="apply-old-ref-to-v2",
            )
        )


def test_policy_auto_approval_and_supersession_staleness_propagation(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _create_scope(harness, key="stale")
    func_v1 = _propose_functional(harness, key="stale-f1")
    _submit(harness, func_v1, key="stale-f1")
    _, applied = _approve_human(harness, func_v1, key="stale-f1")
    assert applied is not None and applied.outcome == "APPROVED"
    assert harness.engine.get_version(func_v1.artifact_id, 1).status == "APPROVED"

    func_ref = ArtifactRefModel.from_domain(
        ArtifactRef(ArtifactId(func_v1.artifact_id), 1, ContentHash(func_v1.content_hash), SchemaVersion(1))
    )
    tech = _propose(
        harness,
        key="stale-tech",
        artifact_type=ArtifactType.TECHNICAL_SPECIFICATION,
        content=technical_content(),
        caller=caller_model("architecture_agent"),
        upstream_refs=[func_ref],
    )
    tech_validation = _submit(harness, tech, key="stale-tech", caller=caller_model("architecture_agent"))
    assert tech_validation.promoted is True
    _, tech_applied = _approve_human(harness, tech, key="stale-tech", caller=caller_model("architecture_agent"))
    assert tech_applied is not None and tech_applied.outcome == "APPROVED"

    # New functional version approved supersedes v1 and marks technical stale.
    func_v2_content = functional_content([requirement("REQ-001"), requirement("REQ-002")])
    current_revision = harness.engine.get_artifact(func_v1.artifact_id).revision
    func_v2 = _propose_functional(
        harness,
        key="stale-f2",
        artifact_id=func_v1.artifact_id,
        expected_version=current_revision,
        content=func_v2_content,
    )
    _submit(harness, func_v2, key="stale-f2")
    _, v2_applied = _approve_human(harness, func_v2, key="stale-f2")
    assert v2_applied is not None and v2_applied.outcome == "APPROVED"
    assert harness.engine.get_version(func_v1.artifact_id, 1).status == "SUPERSEDED"
    assert harness.engine.get_version(func_v1.artifact_id, 2).status == "APPROVED"

    tech_view = harness.engine.get_version(tech.artifact_id, 1)
    assert tech_view.freshness == "STALE"
    assert tech_view.usable is False
    assert tech_view.approval_valid is False
    assert tech_view.status == "APPROVED"  # history preserved
    stale_list = harness.engine.list_stale_artifacts(DEFAULT_SCOPE_ID)
    assert any(item.artifact_id == tech.artifact_id for item in stale_list)
    impact = harness.engine.get_obsolescence_impact(func_v1.artifact_id, 1)
    assert any(item.artifact_id == tech.artifact_id for item in impact.dependents)
    event_types = {event.event_type for event in harness.factory.state.events}
    assert {"ArtifactApproved", "ArtifactSuperseded", "ArtifactBecameStale"} <= event_types

    # Policy auto approval for TASK.
    task = _propose(
        harness,
        key="stale-task",
        artifact_type=ArtifactType.TASK,
        content=task_content(),
        caller=caller_model("planning_agent"),
    )
    task_validation = _submit(harness, task, key="stale-task", caller=caller_model("planning_agent"))
    assert task_validation.promoted is True
    auto = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=task.artifact_id,
            version_id=task.version_id,
            caller=caller_model("planning_agent"),
            idempotency_key="approve-task",
        )
    )
    assert auto.outcome == "APPROVED"
    assert harness.engine.get_version(task.artifact_id, 1).status == "APPROVED"


def test_queries_external_reference_retraction_and_approval_not_applicable(tmp_path: Path) -> None:
    harness = make_engine_harness(tmp_path)
    _create_scope(harness, key="misc")
    with pytest.raises(NotFoundError):
        harness.engine.get_artifact(UUID(int=99999))
    with pytest.raises(UnauthorizedActorError):
        harness.engine.record_external_reference(
            RecordExternalReferenceCommand(
                scope_id=DEFAULT_SCOPE_ID,
                kind=ExternalReferenceKind.CODE_CHANGE,
                external_id="commit-1",
                external_version="1",
                content_hash="sha256:" + "a" * 64,
                source_context="code_repository",
                caller=caller_model("product_agent"),
                idempotency_key="ext-unauth",
            )
        )
    ext = harness.engine.record_external_reference(
        RecordExternalReferenceCommand(
            scope_id=DEFAULT_SCOPE_ID,
            kind=ExternalReferenceKind.CODE_CHANGE,
            external_id="commit-1",
            external_version="1",
            content_hash="sha256:" + "a" * 64,
            source_context="code_repository",
            caller=caller_model("coding_agent"),
            idempotency_key="ext-1",
        )
    )
    assert ext.created is True
    duplicate = harness.engine.record_external_reference(
        RecordExternalReferenceCommand(
            scope_id=DEFAULT_SCOPE_ID,
            kind=ExternalReferenceKind.CODE_CHANGE,
            external_id="commit-1",
            external_version="1",
            content_hash="sha256:" + "a" * 64,
            source_context="code_repository",
            caller=caller_model("coding_agent"),
            idempotency_key="ext-1-dup",
        )
    )
    assert duplicate.created is False
    assert duplicate.external_reference_id == ext.external_reference_id
