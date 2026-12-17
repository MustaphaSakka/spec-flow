from __future__ import annotations

import json
from uuid import UUID

import pytest
from pydantic import ValidationError

from specflow.github_integration.application.contracts.workflow_requested import WorkflowRequestedV1
from support import FIXED_NOW, make_intake

INTAKE = make_intake()
EVENT_ID = UUID("00000000-0000-0000-0000-0000000000aa")


def _event() -> WorkflowRequestedV1:
    return WorkflowRequestedV1.from_intake(
        intake=INTAKE,
        event_id=EVENT_ID,
        occurred_at=FIXED_NOW,
        correlation_id="corr-1",
        app_id=111222,
    )


def test_workflow_requested_v1_contract_fields_and_aliases() -> None:
    payload = _event().to_outbox_payload()
    assert payload["eventId"] == str(EVENT_ID)
    assert payload["eventType"] == "WorkflowRequested"
    assert payload["schemaVersion"] == "1"
    assert payload["occurredAt"].startswith("2026-12-17T15:00:00")
    assert payload["idempotencyKey"] == "github:issue:123456789:42"
    assert payload["correlationId"] == "corr-1"
    assert payload["intakeId"] == str(INTAKE.id.value)
    assert payload["source"] == "github"
    assert payload["deliveryId"] == INTAKE.source_delivery_id.value
    assert payload["repository"] == {
        "id": 123456789,
        "fullName": "org/repo",
        "defaultBranch": "main",
        "installationId": 987654,
        "appId": 111222,
    }
    issue = payload["issue"]
    assert issue["number"] == 42
    assert issue["labels"] == ["specflow"]
    assert issue["untrusted"] is True
    assert issue["contentHash"].startswith("sha256:")
    assert payload["activation"] == {"label": "specflow", "rule": "label-opt-in", "policyVersion": "1"}


def test_workflow_requested_contract_round_trips_and_contains_no_secret() -> None:
    payload = _event().to_outbox_payload()
    serialized = json.dumps(payload)
    lowered = serialized.lower()
    for forbidden in ("secret", "signature", "token", "password"):
        assert forbidden not in lowered
    model = WorkflowRequestedV1.model_validate(payload)
    assert model == _event()


def test_workflow_requested_contract_forbids_unknown_fields() -> None:
    payload = _event().to_outbox_payload()
    payload["extra"] = "nope"
    with pytest.raises(ValidationError):
        WorkflowRequestedV1.model_validate(payload)


def test_workflow_requested_contract_rejects_wrong_schema_version_or_untrusted_false() -> None:
    payload = _event().to_outbox_payload()
    payload["schemaVersion"] = "2"
    with pytest.raises(ValidationError):
        WorkflowRequestedV1.model_validate(payload)
    payload = _event().to_outbox_payload()
    payload["issue"]["untrusted"] = False
    with pytest.raises(ValidationError):
        WorkflowRequestedV1.model_validate(payload)
