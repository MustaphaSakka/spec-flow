from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from specflow.human_approval.adapters.inbound.cli import build_parser
from specflow.human_approval.adapters.outbound.identity.local_config import (
    LocalIdentityProvider,
    load_local_operators,
    parse_local_operators,
)
from specflow.human_approval.domain.errors import (
    ApprovalRequestAlreadyDecidedError,
    IdentityProviderUnavailableError,
    InvalidApprovalRequestError,
    InvalidDecisionError,
)
from specflow.human_approval.domain.model import (
    ApprovalDecision,
    ApprovalRequest,
)
from specflow.human_approval.domain.value_objects import (
    ApprovalStatus,
    ArtifactTarget,
    DecisionOutcome,
    GateType,
    OperatorPrincipal,
    TargetType,
    target_type_for_gate,
)

NOW = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
HASH = "sha256:" + "a" * 64


def _principal(
    operator_id: str = "alice",
    *,
    roles: set[str] | None = None,
    permissions: set[str] | None = None,
) -> OperatorPrincipal:
    return OperatorPrincipal(
        operator_id=operator_id,
        roles=frozenset(roles or {"maintainer"}),
        permissions=frozenset(permissions or {"approval.read", "approval.decide"}),
    )


def _target(gate: GateType = GateType.SPEC) -> ArtifactTarget:
    return ArtifactTarget(
        scope_id=uuid4(),
        artifact_id=uuid4(),
        artifact_type="FUNCTIONAL_SPECIFICATION" if gate is GateType.SPEC else "IMPLEMENTATION_PLAN",
        version=1,
        version_id=uuid4(),
        content_hash=HASH,
        schema_version=1,
    )


def _request(gate: GateType = GateType.SPEC, target: ArtifactTarget | None = None) -> ApprovalRequest:
    return ApprovalRequest(
        id=uuid4(),
        workflow_run_id=uuid4(),
        workflow_step_id=uuid4(),
        workflow_step_name="specify" if gate is GateType.SPEC else "plan" if gate is GateType.PLAN else "review",
        gate_type=gate,
        status=ApprovalStatus.PENDING,
        target=target if target is not None else (_target(gate) if gate is not GateType.PR else None),
        requested_by="workflow_orchestrator",
        policy_version="mvp-local@v1",
        idempotency_key=f"approval-gate:{uuid4()}",
        correlation_id="corr-unit",
        created_at=NOW,
    )


def test_operator_principal_authorization_is_role_and_permission_scoped() -> None:
    alice = _principal()
    assert alice.kind == "HUMAN"
    assert alice.can_read() and alice.can_decide(GateType.SPEC) and alice.can_decide(GateType.PR)
    viewer = _principal("bob", roles={"viewer"}, permissions={"approval.read", "approval.decide"})
    assert not viewer.can_read() and not viewer.can_decide(GateType.SPEC)
    read_only = _principal("carol", permissions={"approval.read"})
    assert read_only.can_read() and not read_only.can_decide(GateType.SPEC)
    scoped = _principal("dave", permissions={"approval.read", "approval.decide.spec"})
    assert scoped.can_decide(GateType.SPEC)
    assert not scoped.can_decide(GateType.PLAN)
    assert not scoped.can_decide(GateType.PR)
    with pytest.raises(InvalidDecisionError):
        OperatorPrincipal(
            operator_id="simulated-approver",
            roles=frozenset({"maintainer"}),
            permissions=frozenset({"approval.decide"}),
        )
    with pytest.raises(InvalidDecisionError):
        OperatorPrincipal(operator_id=" ", roles=frozenset({"maintainer"}), permissions=frozenset({"approval.read"}))
    with pytest.raises(InvalidDecisionError):
        OperatorPrincipal(operator_id="x", roles=frozenset(), permissions=frozenset({"approval.read"}))


def test_request_and_decision_invariants() -> None:
    assert target_type_for_gate(GateType.SPEC) is TargetType.ARTIFACT
    assert target_type_for_gate(GateType.PR) is TargetType.WORKFLOW_GATE
    request = _request()
    assert request.status is ApprovalStatus.PENDING
    decision = ApprovalDecision.create(
        decision_id=uuid4(),
        request_id=request.id,
        principal=_principal(),
        decision=DecisionOutcome.APPROVED,
        comment="  conforme  ",
        decided_at=NOW,
    )
    assert decision.comment == "conforme"
    assert decision.operator_roles == ("maintainer",)
    updated = request.apply_decision(DecisionOutcome.APPROVED, NOW)
    assert updated.status is ApprovalStatus.APPROVED
    assert updated.decided_at == NOW
    with pytest.raises(ApprovalRequestAlreadyDecidedError):
        updated.apply_decision(DecisionOutcome.REJECTED, NOW)
    with pytest.raises(InvalidDecisionError):
        ApprovalDecision(
            id=uuid4(),
            request_id=request.id,
            operator_id="simulated-approver",
            operator_roles=("maintainer",),
            decision=DecisionOutcome.APPROVED,
            comment=None,
            decided_at=NOW,
        )
    assert _request(GateType.PR).target is None
    with pytest.raises(InvalidApprovalRequestError):
        _request(GateType.SPEC, _target(GateType.PLAN))
    with pytest.raises(InvalidApprovalRequestError):
        ArtifactTarget(
            scope_id=uuid4(),
            artifact_id=uuid4(),
            artifact_type="FUNCTIONAL_SPECIFICATION",
            version=0,
            version_id=uuid4(),
            content_hash=HASH,
            schema_version=1,
        )
    with pytest.raises(InvalidApprovalRequestError):
        ApprovalRequest(
            id=uuid4(),
            workflow_run_id=uuid4(),
            workflow_step_id=None,
            workflow_step_name="specify",
            gate_type=GateType.PR,
            status=ApprovalStatus.PENDING,
            target=_target(GateType.SPEC),
            requested_by="workflow_orchestrator",
            policy_version="v1",
            idempotency_key="k",
            correlation_id="c",
            created_at=NOW,
        )


def test_local_identity_configuration_parses_mapping_and_list_fail_closed(tmp_path: Path) -> None:
    mapping = {
        "operators": {
            "alice": {"roles": ["maintainer"], "permissions": ["approval.read", "approval.decide"]},
            "bob": {"roles": ["operator"], "permissions": ["approval.read", "approval.decide.spec"]},
        }
    }
    principals = parse_local_operators(mapping)
    assert set(principals) == {"alice", "bob"}
    assert principals["alice"].can_decide(GateType.PR)
    assert principals["bob"].can_decide(GateType.SPEC) and not principals["bob"].can_decide(GateType.PR)
    listing = parse_local_operators(
        {"operators": [{"operator_id": "carol", "roles": ["operator"], "permissions": ["approval.read"]}]}
    )
    assert set(listing) == {"carol"}
    with pytest.raises(InvalidDecisionError):
        parse_local_operators(
            {"operators": {"simulated-approver": {"roles": ["maintainer"], "permissions": ["approval.decide"]}}}
        )
    with pytest.raises(InvalidDecisionError):
        parse_local_operators(
            {"operators": {"alice": {"roles": ["maintainer"], "permissions": ["approval.decide"], "extra": 1}}}
        )
    with pytest.raises(IdentityProviderUnavailableError):
        load_local_operators(tmp_path / "missing.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not-json", encoding="utf-8")
    with pytest.raises(IdentityProviderUnavailableError):
        load_local_operators(broken)
    valid = tmp_path / "operators.json"
    valid.write_text(json.dumps(mapping), encoding="utf-8")
    provider = LocalIdentityProvider.from_file(valid)
    assert provider.resolve("alice") is not None
    assert provider.resolve("unknown") is None
    assert provider.operator_ids() == ("alice", "bob")


def test_cli_parser_supports_required_operator_commands() -> None:
    parser = build_parser()
    assert parser.parse_args(["pending"]).command == "pending"
    request_id = uuid4()
    show = parser.parse_args(["show", str(request_id)])
    assert show.command == "show" and show.request_id == request_id
    approve = parser.parse_args(["approve", str(request_id), "--comment", "ok", "--idempotency-key", "k"])
    assert approve.command == "approve" and approve.comment == "ok" and approve.idempotency_key == "k"
    reject = parser.parse_args(["reject", str(request_id), "--comment", "missing"])
    assert reject.command == "reject" and reject.comment == "missing"
    history = parser.parse_args(["history", "--request-id", str(request_id)])
    assert history.command == "history" and history.request_id == request_id
    assert parser.parse_args(["artifact", str(request_id)]).command == "artifact"
