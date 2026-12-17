"""Codes de raison normalisés, sûrs à journaliser (jamais de contenu non fiable)."""

from __future__ import annotations

from .value_objects import ensure_safe_code

ACCEPTED = "accepted"
UNSUPPORTED_EVENT = "unsupported_event"
UNSUPPORTED_ACTION = "unsupported_action"
REPOSITORY_NOT_ALLOWED = "repository_not_allowed"
REPOSITORY_MISMATCH = "repository_mismatch"
INSTALLATION_MISMATCH = "installation_mismatch"
APPLICATION_MISMATCH = "application_mismatch"
ISSUE_NOT_OPEN = "issue_not_open"
ACTIVATION_LABEL_ABSENT = "activation_label_absent"
DUPLICATE_DELIVERY = "duplicate_delivery"
DUPLICATE_ISSUE = "duplicate_issue"
INVALID_SIGNATURE = "invalid_signature"
MALFORMED_PAYLOAD = "malformed_payload"


def validate_reason_code(value: str) -> str:
    """Valide un code de raison normalisé."""
    return ensure_safe_code(value, "reason_code")
