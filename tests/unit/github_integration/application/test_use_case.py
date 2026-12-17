from __future__ import annotations

import pytest

from specflow.github_integration.application.dto import ResultOutcome
from specflow.github_integration.application.errors import InvalidSignatureError, MalformedWebhookError
from specflow.github_integration.domain import reasons
from specflow.github_integration.domain.model import DeliveryOutcome, RegisteredRepository
from specflow.github_integration.domain.value_objects import InstallationId
from support import (
    DEFAULT_SECRET,
    FixedVerifier,
    make_harness,
    make_issue_payload,
    make_raw_request,
    make_registered_repository,
)


def test_valid_labeled_issue_is_accepted_and_outbox_written_once() -> None:
    harness = make_harness()
    request = make_raw_request()
    result = harness.use_case.execute(request)
    assert result.outcome is ResultOutcome.ACCEPTED
    assert result.reason_code == reasons.ACCEPTED
    assert result.intake_id is not None

    store = harness.factory.store
    assert len(store.deliveries) == 1
    delivery = next(iter(store.deliveries.values()))
    assert delivery.outcome is DeliveryOutcome.ACCEPTED_FOR_WORKFLOW
    assert delivery.intake_id == result.intake_id
    from specflow.github_integration.domain.value_objects import PayloadHash

    assert delivery.payload_hash == PayloadHash.from_bytes(request.raw_body)
    assert delivery.correlation_id is not None and delivery.correlation_id.value == "corr-1"

    assert len(store.intakes) == 1
    intake = next(iter(store.intakes.values()))
    assert intake.id == result.intake_id
    assert intake.idempotency_key == "github:issue:123456789:42"

    assert len(store.outbox) == 1
    event = store.outbox[0]
    assert event.event_type == "WorkflowRequested"
    assert event.schema_version == "1"
    assert event.idempotency_key == "github:issue:123456789:42"
    assert event.correlation_id == "corr-1"
    assert event.intake_id == result.intake_id.value
    assert event.issue.untrusted is True

    record = harness.logger.records[-1]
    level, event_name, fields = record
    assert (level, event_name) == ("info", "github_webhook_processed")
    assert fields["delivery_id"] == "72d3162e-cc78-11e3-81ab-4c9367dc0958"
    assert fields["repository_id"] == 123456789
    assert fields["issue_number"] == 42
    assert fields["outcome"] == "accepted"
    assert fields["reason_code"] == "accepted"
    assert "title" not in fields and "body" not in fields


def test_duplicate_delivery_returns_same_result_without_second_effects() -> None:
    harness = make_harness()
    first = harness.use_case.execute(make_raw_request())
    second = harness.use_case.execute(make_raw_request())
    assert first.outcome is ResultOutcome.ACCEPTED
    assert second.outcome is ResultOutcome.DUPLICATE
    assert second.intake_id == first.intake_id
    assert second.reason_code == reasons.DUPLICATE_DELIVERY
    store = harness.factory.store
    assert len(store.deliveries) == 1
    assert len(store.intakes) == 1
    assert len(store.outbox) == 1
    assert len(harness.factory.created) == 2


def test_replayed_ignored_delivery_returns_ignored_result() -> None:
    harness = make_harness()
    payload = make_issue_payload(issue={"labels": []})
    first = harness.use_case.execute(make_raw_request(payload=payload))
    second = harness.use_case.execute(make_raw_request(payload=payload))
    assert first.outcome is ResultOutcome.IGNORED
    assert second.outcome is ResultOutcome.IGNORED
    assert second.reason_code == reasons.ACTIVATION_LABEL_ABSENT
    assert len(harness.factory.store.deliveries) == 1


def test_second_triggering_delivery_for_same_issue_is_duplicate_issue() -> None:
    harness = make_harness()
    first = harness.use_case.execute(make_raw_request())
    second = harness.use_case.execute(
        make_raw_request(
            payload=make_issue_payload(action="opened"),
            delivery_id="another-delivery-id",
        )
    )
    assert first.outcome is ResultOutcome.ACCEPTED
    assert second.outcome is ResultOutcome.DUPLICATE
    assert second.reason_code == reasons.DUPLICATE_ISSUE
    assert second.intake_id == first.intake_id
    store = harness.factory.store
    assert len(store.deliveries) == 2
    assert len(store.intakes) == 1
    assert len(store.outbox) == 1


def test_non_issue_event_is_ignored_and_persisted() -> None:
    harness = make_harness()
    result = harness.use_case.execute(make_raw_request(event_type="push", payload={"zen": "hello"}))
    assert result.outcome is ResultOutcome.IGNORED
    assert result.reason_code == reasons.UNSUPPORTED_EVENT
    store = harness.factory.store
    delivery = next(iter(store.deliveries.values()))
    assert delivery.outcome is DeliveryOutcome.IGNORED
    assert delivery.event_type == "push"
    assert delivery.reason_code == reasons.UNSUPPORTED_EVENT
    assert not store.intakes
    assert not store.outbox


def test_non_triggering_action_is_ignored() -> None:
    harness = make_harness()
    result = harness.use_case.execute(make_raw_request(payload=make_issue_payload(action="edited")))
    assert result.outcome is ResultOutcome.IGNORED
    assert result.reason_code == reasons.UNSUPPORTED_ACTION
    delivery = next(iter(harness.factory.store.deliveries.values()))
    assert delivery.action == "edited"
    assert not harness.factory.store.intakes


def test_invalid_signature_stops_before_decoder_and_persistence() -> None:
    harness = make_harness(verifier=FixedVerifier(False))
    with pytest.raises(InvalidSignatureError):
        harness.use_case.execute(make_raw_request())
    assert harness.decoder.calls == 0
    assert harness.factory.created == []
    assert not harness.factory.store.deliveries
    level, event_name, fields = harness.logger.records[-1]
    assert level == "security"
    assert event_name == "github_webhook_rejected"
    assert fields["reason_code"] == reasons.INVALID_SIGNATURE
    assert "raw_body" not in fields
    assert "signature" not in fields
    assert DEFAULT_SECRET not in repr(fields)


def test_malformed_payload_stops_before_persistence() -> None:
    harness = make_harness(decoder_error=MalformedWebhookError("invalid"))
    with pytest.raises(MalformedWebhookError):
        harness.use_case.execute(make_raw_request())
    assert harness.factory.created == []
    level, event_name, fields = harness.logger.records[-1]
    assert level == "warning"
    assert event_name == "github_webhook_rejected"
    assert fields["reason_code"] == reasons.MALFORMED_PAYLOAD


@pytest.mark.parametrize(
    ("repositories", "overrides", "expected_reason"),
    [
        ([], {}, reasons.REPOSITORY_NOT_ALLOWED),
        ([make_registered_repository(active=False)], {}, reasons.REPOSITORY_NOT_ALLOWED),
        ([make_registered_repository(installation_id=InstallationId(111))], {}, reasons.INSTALLATION_MISMATCH),
        ([make_registered_repository(full_name="org/other")], {}, reasons.REPOSITORY_MISMATCH),
        ([], {"target_type": "repository"}, reasons.REPOSITORY_NOT_ALLOWED),
        ([make_registered_repository()], {"target_type": "repository"}, reasons.APPLICATION_MISMATCH),
    ],
)
def test_unauthorized_repository_or_installation_is_rejected(
    repositories: list[RegisteredRepository],
    overrides: dict[str, str],
    expected_reason: str,
) -> None:
    harness = make_harness(repositories=repositories)
    result = harness.use_case.execute(make_raw_request(**overrides))
    assert result.outcome is ResultOutcome.REJECTED
    assert result.reason_code == expected_reason
    store = harness.factory.store
    delivery = next(iter(store.deliveries.values()))
    assert delivery.outcome is DeliveryOutcome.REJECTED_POLICY
    assert delivery.reason_code == expected_reason
    assert not store.intakes
    assert not store.outbox


def test_app_id_mismatch_is_rejected_and_match_is_accepted() -> None:
    repositories = [make_registered_repository()]
    mismatch = make_harness(repositories=repositories, app_id=111222)
    rejected = mismatch.use_case.execute(make_raw_request(target_type="integration", target_id="999999"))
    assert rejected.outcome is ResultOutcome.REJECTED
    assert rejected.reason_code == reasons.APPLICATION_MISMATCH

    matching = make_harness(repositories=repositories, app_id=111222)
    accepted = matching.use_case.execute(make_raw_request(target_type="integration", target_id="111222"))
    assert accepted.outcome is ResultOutcome.ACCEPTED
    assert matching.factory.store.outbox[0].repository.app_id == 111222


def test_closed_issue_is_ignored() -> None:
    harness = make_harness()
    payload = make_issue_payload(issue={"state": "closed"})
    result = harness.use_case.execute(make_raw_request(payload=payload))
    assert result.outcome is ResultOutcome.IGNORED
    assert result.reason_code == reasons.ISSUE_NOT_OPEN
    delivery = next(iter(harness.factory.store.deliveries.values()))
    assert delivery.outcome is DeliveryOutcome.IGNORED
    assert delivery.reason_code == reasons.ISSUE_NOT_OPEN


def test_missing_activation_label_is_ignored() -> None:
    harness = make_harness()
    payload = make_issue_payload(issue={"labels": [{"name": "bug"}]})
    result = harness.use_case.execute(make_raw_request(payload=payload))
    assert result.outcome is ResultOutcome.IGNORED
    assert result.reason_code == reasons.ACTIVATION_LABEL_ABSENT
    assert not harness.factory.store.intakes
    assert not harness.factory.store.outbox


def test_custom_label_repository_activation() -> None:
    harness = make_harness(
        repositories=[make_registered_repository(activation_label="ready-for-bot", policy_version="7")]
    )
    payload = make_issue_payload(issue={"labels": [{"name": "ready-for-bot"}]})
    result = harness.use_case.execute(make_raw_request(payload=payload))
    assert result.outcome is ResultOutcome.ACCEPTED
    event = harness.factory.store.outbox[0]
    assert event.activation.label == "ready-for-bot"
    assert event.activation.policy_version == "7"


def test_outbox_failure_rolls_back_and_logs_error() -> None:
    harness = make_harness()
    harness.factory.fail_on_outbox = True
    with pytest.raises(RuntimeError, match="simulated outbox failure"):
        harness.use_case.execute(make_raw_request())
    uow = harness.factory.created[-1]
    assert uow.rolled_back is True
    assert not uow.committed
    assert not harness.factory.store.deliveries
    assert not harness.factory.store.intakes
    assert not harness.factory.store.outbox
    level, event_name, fields = harness.logger.records[-1]
    assert level == "error"
    assert event_name == "github_webhook_error"
    assert fields["error_type"] == "RuntimeError"


def test_commit_failure_rolls_back_and_propagates() -> None:
    harness = make_harness()
    harness.factory.fail_on_commit = True
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        harness.use_case.execute(make_raw_request())
    uow = harness.factory.created[-1]
    assert uow.rolled_back is True
    assert not harness.factory.store.deliveries
    assert not harness.factory.store.outbox


def test_correlation_generated_when_missing() -> None:
    harness = make_harness()
    request = make_raw_request(correlation_id=None)
    result = harness.use_case.execute(request)
    assert result.outcome is ResultOutcome.ACCEPTED
    record_fields = harness.logger.records[-1][2]
    assert record_fields["correlation_id"] is not None
    assert str(record_fields["correlation_id"]) in harness.factory.store.outbox[0].correlation_id


def test_real_json_logger_never_logs_secret_body_or_title(caplog) -> None:  # type: ignore[no-untyped-def]
    import logging

    from specflow.github_integration.adapters.outbound.logging.structured import JsonStructuredLogger

    caplog.set_level(logging.INFO, logger="specflow.github_integration")
    harness = make_harness(logger=JsonStructuredLogger())
    payload = make_issue_payload(issue={"title": "TOP_SECRET_TITLE_VALUE", "body": "TOP_SECRET_BODY_VALUE"})
    result = harness.use_case.execute(make_raw_request(payload=payload))
    assert result.outcome is ResultOutcome.ACCEPTED
    logs = caplog.text
    assert "github_webhook_processed" in logs
    assert "72d3162e-cc78-11e3-81ab-4c9367dc0958" in logs
    assert "accepted" in logs
    assert "TOP_SECRET_TITLE_VALUE" not in logs
    assert "TOP_SECRET_BODY_VALUE" not in logs
    assert DEFAULT_SECRET not in logs
    assert "raw_body" not in logs


def test_real_json_logger_does_not_log_invalid_signature_or_body(caplog) -> None:  # type: ignore[no-untyped-def]
    import logging

    from specflow.github_integration.adapters.outbound.logging.structured import JsonStructuredLogger

    caplog.set_level(logging.INFO, logger="specflow.github_integration")
    harness = make_harness(verifier=FixedVerifier(False), logger=JsonStructuredLogger())
    payload = make_issue_payload(issue={"title": "TOP_SECRET_TITLE_VALUE"})
    with pytest.raises(InvalidSignatureError):
        harness.use_case.execute(make_raw_request(payload=payload))
    logs = caplog.text
    assert "github_webhook_rejected" in logs
    assert "invalid_signature" in logs
    assert "TOP_SECRET_TITLE_VALUE" not in logs
    assert DEFAULT_SECRET not in logs
    assert "X-Hub-Signature" not in logs
