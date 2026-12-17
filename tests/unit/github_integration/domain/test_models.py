from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest

from specflow.github_integration.domain import reasons
from specflow.github_integration.domain.activation import ActivationDecision
from specflow.github_integration.domain.errors import InvalidDomainStateError, InvalidValueError
from specflow.github_integration.domain.model import (
    DeliveryOutcome,
    IntakeStatus,
    WebhookDelivery,
)
from specflow.github_integration.domain.value_objects import (
    DeliveryId,
    IntakeId,
    LabelName,
    PayloadHash,
    RepositoryId,
)
from support import FIXED_NOW, make_intake, make_registered_repository

NOW = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)


def _delivery(**overrides: object) -> WebhookDelivery:
    values: dict[str, object] = {
        "delivery_id": DeliveryId("delivery-1"),
        "event_type": "issues",
        "payload_hash": PayloadHash.from_bytes(b"payload"),
        "received_at": NOW,
        "outcome": DeliveryOutcome.ACCEPTED_FOR_WORKFLOW,
        "reason_code": reasons.ACCEPTED,
        "intake_id": IntakeId(UUID(int=1)),
        "processed_at": NOW,
    }
    values.update(overrides)
    return WebhookDelivery(**values)  # type: ignore[arg-type]


def test_registered_repository_builds_ref_and_validates() -> None:
    repo = make_registered_repository()
    ref = repo.to_repository_ref()
    assert ref.repository_id == RepositoryId(123456789)
    assert ref.full_name == "org/repo"
    with pytest.raises(InvalidValueError):
        make_registered_repository(full_name="invalid")
    with pytest.raises(InvalidValueError):
        make_registered_repository(policy_version="")


def test_webhook_delivery_accepted_requires_intake() -> None:
    with pytest.raises(InvalidDomainStateError):
        _delivery(intake_id=None)


@pytest.mark.parametrize(
    "outcome",
    [
        DeliveryOutcome.IGNORED,
        DeliveryOutcome.DUPLICATE,
        DeliveryOutcome.REJECTED_POLICY,
        DeliveryOutcome.REJECTED_AUTH,
    ],
)
def test_non_accepted_delivery_requires_reason(outcome: DeliveryOutcome) -> None:
    with pytest.raises(InvalidDomainStateError):
        _delivery(outcome=outcome, reason_code=None, intake_id=None)


def test_webhook_delivery_rejects_unsafe_event_or_reason() -> None:
    with pytest.raises(InvalidValueError):
        _delivery(event_type="bad event")
    with pytest.raises(InvalidDomainStateError):
        _delivery(outcome=DeliveryOutcome.IGNORED, reason_code=None, intake_id=None)
    with pytest.raises(InvalidValueError):
        _delivery(outcome=DeliveryOutcome.IGNORED, reason_code="Bad Reason", intake_id=None)


def test_issue_intake_is_valid_and_has_deterministic_key() -> None:
    intake = make_intake()
    assert intake.idempotency_key == "github:issue:123456789:42"
    assert intake.repository.installation_id.value == 987654
    assert intake.status is IntakeStatus.ACCEPTED_FOR_WORKFLOW
    assert intake.activation.label == LabelName("specflow")


def test_issue_intake_rejects_non_activated_decision() -> None:
    inactive = ActivationDecision(
        activated=False,
        reason_code=reasons.ACTIVATION_LABEL_ABSENT,
        label=LabelName("specflow"),
        policy_version="1",
    )
    with pytest.raises(InvalidDomainStateError):
        make_intake(activation=inactive)


def test_issue_intake_rejects_closed_issue() -> None:
    base = make_intake()
    closed = base.issue.__class__(
        issue_id=base.issue.issue_id,
        number=base.issue.number,
        title=base.issue.title,
        body=base.issue.body,
        author_login=base.issue.author_login,
        labels=base.issue.labels,
        state="closed",
        html_url=base.issue.html_url,
        created_at=base.issue.created_at,
        updated_at=base.issue.updated_at,
    )
    with pytest.raises(InvalidDomainStateError):
        make_intake(issue=closed)


def test_issue_intake_requires_activation_label_on_issue() -> None:
    base = make_intake()
    without_label = base.issue.__class__(
        issue_id=base.issue.issue_id,
        number=base.issue.number,
        title=base.issue.title,
        body=base.issue.body,
        author_login=base.issue.author_login,
        labels=("bug",),
        state="open",
        html_url=base.issue.html_url,
        created_at=base.issue.created_at,
        updated_at=base.issue.updated_at,
    )
    with pytest.raises(InvalidDomainStateError):
        make_intake(issue=without_label)
    assert FIXED_NOW.tzinfo is not None
