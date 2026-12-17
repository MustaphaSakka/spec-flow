from __future__ import annotations

import json
from typing import Any

from fastapi.testclient import TestClient

from specflow.bootstrap.app import create_app
from support import (
    DEFAULT_SECRET,
    Harness,
    issue_body_bytes,
    make_harness,
    make_issue_payload,
    sign_body,
)

DELIVERY_ID = "72d3162e-cc78-11e3-81ab-4c9367dc0958"


def _headers(
    body: bytes,
    *,
    secret: str = DEFAULT_SECRET,
    event: str | None = "issues",
    delivery: str | None = DELIVERY_ID,
    content_type: str = "application/json",
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    headers = {
        "X-Hub-Signature-256": sign_body(secret, body),
        "Content-Type": content_type,
    }
    if event is not None:
        headers["X-GitHub-Event"] = event
    if delivery is not None:
        headers["X-GitHub-Delivery"] = delivery
    if extra:
        headers.update(extra)
    return headers


def _client(harness: Harness, *, max_body_bytes: int = 1_048_576) -> TestClient:
    return TestClient(create_app(harness.use_case, max_body_bytes=max_body_bytes))


def test_valid_webhook_returns_202_accepted() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    response = client.post("/webhooks/github", content=body, headers=_headers(body))
    assert response.status_code == 202
    payload = response.json()
    assert payload["outcome"] == "accepted"
    assert payload["reasonCode"] == "accepted"
    assert payload["intakeId"] == str(next(iter(harness.factory.store.intakes.values())).id)
    assert len(harness.factory.store.outbox) == 1


def test_duplicate_delivery_returns_202_duplicate_same_intake() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    headers = _headers(body)
    first = client.post("/webhooks/github", content=body, headers=headers)
    second = client.post("/webhooks/github", content=body, headers=headers)
    assert first.status_code == 202
    assert second.status_code == 202
    assert first.json()["outcome"] == "accepted"
    assert second.json()["outcome"] == "duplicate"
    assert second.json()["intakeId"] == first.json()["intakeId"]
    assert len(harness.factory.store.deliveries) == 1
    assert len(harness.factory.store.outbox) == 1


def test_issue_without_activation_label_returns_202_ignored() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes(make_issue_payload(issue={"labels": [{"name": "bug"}]}))
    response = client.post("/webhooks/github", content=body, headers=_headers(body))
    assert response.status_code == 202
    assert response.json()["outcome"] == "ignored"
    assert response.json()["reasonCode"] == "activation_label_absent"
    assert not harness.factory.store.outbox


def test_unauthorized_repository_returns_403_without_details() -> None:
    harness = make_harness(repositories=[])
    client = _client(harness)
    body = issue_body_bytes()
    response = client.post("/webhooks/github", content=body, headers=_headers(body))
    assert response.status_code == 403
    assert response.json() == {"error": "forbidden"}
    assert not harness.factory.store.intakes
    delivery = next(iter(harness.factory.store.deliveries.values()))
    assert delivery.reason_code == "repository_not_allowed"


def test_invalid_signature_returns_401_without_effects() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    headers = _headers(body, secret="wrong-secret")
    response = client.post("/webhooks/github", content=body, headers=headers)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}
    assert not harness.factory.store.deliveries
    assert harness.decoder.calls == 0


def test_missing_signature_returns_401() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    headers = _headers(body)
    headers.pop("X-Hub-Signature-256")
    response = client.post("/webhooks/github", content=body, headers=headers)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthorized"}


def test_malformed_payload_returns_400() -> None:
    harness = make_harness()
    client = _client(harness)
    payload = make_issue_payload()
    payload.pop("issue")
    body = issue_body_bytes(payload)
    response = client.post("/webhooks/github", content=body, headers=_headers(body))
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_request"}


def test_missing_event_or_delivery_headers_return_400() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    no_event = client.post("/webhooks/github", content=body, headers=_headers(body, event=None))
    no_delivery = client.post("/webhooks/github", content=body, headers=_headers(body, delivery=None))
    assert no_event.status_code == 400
    assert no_delivery.status_code == 400


def test_body_too_large_returns_413() -> None:
    harness = make_harness()
    client = _client(harness, max_body_bytes=100)
    body = issue_body_bytes()
    response = client.post("/webhooks/github", content=body, headers=_headers(body))
    assert response.status_code == 413
    assert response.json() == {"error": "payload_too_large"}
    assert not harness.factory.store.deliveries


def test_unsupported_content_type_returns_415() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    headers = _headers(body, content_type="text/plain")
    response = client.post("/webhooks/github", content=body, headers=headers)
    assert response.status_code == 415
    assert response.json() == {"error": "unsupported_media_type"}


def test_content_type_with_charset_is_accepted() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    headers = _headers(body, content_type="application/json; charset=utf-8")
    response = client.post("/webhooks/github", content=body, headers=headers)
    assert response.status_code == 202


def test_internal_error_returns_generic_500_with_correlation_id() -> None:
    harness = make_harness()
    harness.factory.fail_on_outbox = True
    client = _client(harness)
    body = issue_body_bytes()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    traceparent = f"00-{trace_id}-00f067aa0ba902b7-01"
    headers = _headers(body, extra={"traceparent": traceparent})
    response = client.post("/webhooks/github", content=body, headers=headers)
    assert response.status_code == 500
    assert response.json() == {"error": "internal_error", "correlationId": trace_id}
    assert "simulated outbox failure" not in response.text
    assert not harness.factory.store.deliveries
    assert not harness.factory.store.outbox


def test_traceparent_correlation_is_propagated_to_event_and_logs() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    traceparent = f"00-{trace_id}-00f067aa0ba902b7-01"
    response = client.post("/webhooks/github", content=body, headers=_headers(body, extra={"traceparent": traceparent}))
    assert response.status_code == 202
    assert harness.factory.store.outbox[0].correlation_id == trace_id
    fields = harness.logger.records[-1][2]
    assert fields["correlation_id"] == trace_id
    assert fields["trace_id"] == trace_id


def test_invalid_traceparent_is_ignored_safely() -> None:
    harness = make_harness()
    client = _client(harness)
    body = issue_body_bytes()
    response = client.post(
        "/webhooks/github",
        content=body,
        headers=_headers(body, extra={"traceparent": "not-a-traceparent"}),
    )
    assert response.status_code == 202
    assert len(harness.factory.store.outbox) == 1


def test_unknown_event_returns_202_ignored() -> None:
    harness = make_harness()
    client = _client(harness)
    body = json.dumps({"zen": "hi"}).encode()
    headers = _headers(body, event="push")
    response = client.post("/webhooks/github", content=body, headers=headers)
    assert response.status_code == 202
    assert response.json()["outcome"] == "ignored"
    assert response.json()["reasonCode"] == "unsupported_event"


def test_response_never_contains_secret_or_issue_content() -> None:
    harness = make_harness()
    client = _client(harness)
    secret_title = "TOP_SECRET_TITLE_VALUE"
    payload: dict[str, Any] = make_issue_payload(issue={"title": secret_title})
    body = issue_body_bytes(payload)
    response = client.post("/webhooks/github", content=body, headers=_headers(body))
    assert response.status_code == 202
    assert DEFAULT_SECRET not in response.text
    assert secret_title not in response.text
