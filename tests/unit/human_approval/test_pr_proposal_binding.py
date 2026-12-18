from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from specflow.human_approval.domain.errors import InvalidApprovalRequestError
from specflow.human_approval.domain.model import ApprovalRequest
from specflow.human_approval.domain.value_objects import (
    ApprovalStatus,
    ArtifactTarget,
    DecisionOutcome,
    GateType,
    PullRequestProposal,
)

SHA = "b" * 40


def _proposal(**overrides: object) -> PullRequestProposal:
    values: dict[str, object] = {
        "repository_full_name": "org/sample",
        "installation_id": 1,
        "source_branch": "specflow/run-1",
        "base_branch": "main",
        "commit_sha": SHA,
        "title": "SpecFlow change",
        "body": "Body from SDD artifacts",
        "issue_number": 7,
        "artifact_references": ("artifact-1", "artifact-2"),
        "task_references": ("task-1",),
        "test_references": ("test-run:1",),
        "evidence_references": ("evidence:1",),
        "architecture_decisions": ("Keep deterministic orchestration",),
    }
    values.update(overrides)
    return PullRequestProposal(**values)  # type: ignore[arg-type]


def test_pr_proposal_hash_is_deterministic_and_binds_all_content_fields() -> None:
    proposal = _proposal()
    digest = proposal.content_hash()
    assert digest.startswith("sha256:") and len(digest) == 71
    assert proposal.content_hash() == digest
    assert PullRequestProposal.from_payload(proposal.to_payload()).content_hash() == digest
    for change in (
        {"commit_sha": "c" * 40},
        {"source_branch": "specflow/run-2"},
        {"base_branch": "release"},
        {"title": "Other title"},
        {"body": "Other body"},
        {"repository_full_name": "org/other"},
        {"installation_id": 2},
        {"test_references": ("test-run:2",)},
        {"evidence_references": ("evidence:2",)},
        {"task_references": ("task-2",)},
    ):
        assert _proposal(**change).content_hash() != digest


def test_pr_proposal_rejects_uncontrolled_branch_bad_sha_and_missing_references() -> None:
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(source_branch="main")
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(base_branch="specflow/run-1")
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(source_branch="specflow/../escape")
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(commit_sha="not-a-sha")
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(artifact_references=())
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(task_references=())
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(test_references=())
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(evidence_references=())
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(installation_id=0)
    with pytest.raises(InvalidApprovalRequestError):
        _proposal(body="")
    with pytest.raises(InvalidApprovalRequestError):
        PullRequestProposal.from_payload({"schema_version": "2"})


def test_approval_request_binds_immutable_proposal_and_rejects_mix_with_artifact_target() -> None:
    now = datetime(2026, 12, 18, 15, 0, tzinfo=UTC)
    proposal = _proposal()
    request = ApprovalRequest(
        id=uuid4(),
        workflow_run_id=uuid4(),
        workflow_step_id=uuid4(),
        workflow_step_name="review",
        gate_type=GateType.PR,
        status=ApprovalStatus.PENDING,
        target=None,
        requested_by="workflow_orchestrator",
        policy_version="mvp-local@v1",
        idempotency_key="approval-gate:proposal-hash",
        correlation_id="corr-1",
        created_at=now,
        proposal=proposal,
    )
    assert request.proposal_hash == proposal.content_hash()
    decided = request.apply_decision(DecisionOutcome.APPROVED, now)
    assert decided.status is ApprovalStatus.APPROVED
    assert decided.proposal == proposal
    assert decided.proposal_hash == proposal.content_hash()

    artifact_target = ArtifactTarget(
        scope_id=uuid4(),
        artifact_id=uuid4(),
        artifact_type="FUNCTIONAL_SPECIFICATION",
        version=1,
        version_id=uuid4(),
        content_hash="sha256:" + "a" * 64,
        schema_version=1,
    )
    with pytest.raises(InvalidApprovalRequestError):
        ApprovalRequest(
            id=uuid4(),
            workflow_run_id=uuid4(),
            workflow_step_id=uuid4(),
            workflow_step_name="specify",
            gate_type=GateType.SPEC,
            status=ApprovalStatus.PENDING,
            target=artifact_target,
            requested_by="workflow_orchestrator",
            policy_version="mvp-local@v1",
            idempotency_key="spec-key",
            correlation_id="corr-2",
            created_at=now,
            proposal=proposal,
        )
