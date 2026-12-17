from __future__ import annotations

from datetime import UTC, datetime

import pytest

from specflow.github_integration.domain import reasons
from specflow.github_integration.domain.activation import (
    ActivationPolicy,
    event_irrelevance_reason,
)
from specflow.github_integration.domain.value_objects import (
    IssueId,
    IssueNumber,
    IssueSnapshot,
    LabelName,
)


def _issue(*, state: str = "open", labels: tuple[str, ...] = ("specflow",)) -> IssueSnapshot:
    return IssueSnapshot(
        issue_id=IssueId(1),
        number=IssueNumber(42),
        title="Title",
        body="Body",
        author_login="octocat",
        labels=labels,
        state=state,
        html_url="https://github.com/org/repo/issues/42",
        created_at=datetime(2026, 12, 17, 14, 0, tzinfo=UTC),
        updated_at=datetime(2026, 12, 17, 14, 0, tzinfo=UTC),
    )


@pytest.mark.parametrize("action", ["opened", "labeled", "reopened"])
def test_relevant_actions_activate_open_labeled_issue(action: str) -> None:
    policy = ActivationPolicy(activation_label=LabelName("specflow"), policy_version="2")
    decision = policy.evaluate(event_type="issues", action=action, issue=_issue())
    assert decision.activated is True
    assert decision.reason_code == reasons.ACCEPTED
    assert decision.policy_version == "2"
    assert decision.label.value == "specflow"


def test_unsupported_event_is_ignored() -> None:
    policy = ActivationPolicy(activation_label=LabelName("specflow"))
    decision = policy.evaluate(event_type="push", action=None, issue=_issue())
    assert decision.activated is False
    assert decision.reason_code == reasons.UNSUPPORTED_EVENT
    assert event_irrelevance_reason("push", None) == reasons.UNSUPPORTED_EVENT


@pytest.mark.parametrize("action", ["edited", "closed", "unlabeled", "assigned", None])
def test_non_triggering_issue_actions_are_ignored(action: str | None) -> None:
    policy = ActivationPolicy(activation_label=LabelName("specflow"))
    decision = policy.evaluate(event_type="issues", action=action, issue=_issue())
    assert decision.activated is False
    assert decision.reason_code == reasons.UNSUPPORTED_ACTION


def test_closed_issue_is_ignored_even_with_label() -> None:
    policy = ActivationPolicy(activation_label=LabelName("specflow"))
    decision = policy.evaluate(event_type="issues", action="labeled", issue=_issue(state="closed"))
    assert decision.activated is False
    assert decision.reason_code == reasons.ISSUE_NOT_OPEN


def test_missing_activation_label_is_ignored() -> None:
    policy = ActivationPolicy(activation_label=LabelName("specflow"))
    decision = policy.evaluate(event_type="issues", action="opened", issue=_issue(labels=("bug",)))
    assert decision.activated is False
    assert decision.reason_code == reasons.ACTIVATION_LABEL_ABSENT


def test_custom_activation_label_is_respected() -> None:
    policy = ActivationPolicy(activation_label=LabelName("ready-for-bot"))
    assert policy.evaluate(event_type="issues", action="labeled", issue=_issue(labels=("ready-for-bot",))).activated
    decision = policy.evaluate(event_type="issues", action="labeled", issue=_issue(labels=("specflow",)))
    assert decision.activated is False
    assert decision.reason_code == reasons.ACTIVATION_LABEL_ABSENT
