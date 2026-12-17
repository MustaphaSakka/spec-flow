from __future__ import annotations

import json
import logging

from specflow.github_integration.adapters.outbound.logging.structured import JsonStructuredLogger


def test_logger_emits_json_and_redacts_sensitive_fields(caplog) -> None:  # type: ignore[no-untyped-def]
    logger = JsonStructuredLogger("specflow.test_logger")
    caplog.set_level(logging.INFO, logger="specflow.test_logger")

    logger.info(
        "github_webhook_processed",
        delivery_id="delivery-1",
        repository_id=123,
        issue_number=42,
        reason_code="accepted",
        raw_body="super-secret-body",
        title="Issue title",
        token="abc123",
    )
    logger.security("github_webhook_rejected", reason_code="invalid_signature", secret="never-log-me")

    messages = [record.getMessage() for record in caplog.records if record.name == "specflow.test_logger"]
    assert len(messages) == 2
    first = json.loads(messages[0])
    assert first["event"] == "github_webhook_processed"
    assert first["level"] == "info"
    assert first["delivery_id"] == "delivery-1"
    assert first["repository_id"] == 123
    assert first["issue_number"] == 42
    assert first["reason_code"] == "accepted"
    assert first["raw_body"] == "[REDACTED]"
    assert first["title"] == "[REDACTED]"
    assert first["token"] == "[REDACTED]"
    assert "super-secret-body" not in messages[0]
    assert "abc123" not in messages[0]

    second = json.loads(messages[1])
    assert second["event"] == "github_webhook_rejected"
    assert second["security"] is True
    assert second["level"] == "warning"
    assert second["secret"] == "[REDACTED]"
    assert "never-log-me" not in messages[1]
