from __future__ import annotations

from datetime import datetime
from hashlib import sha256
from typing import Any

from ..domain.canonical import canonicalize_content

GENESIS_AUDIT_HASH = "0" * 64


def compute_audit_entry_hash(
    *,
    previous_hash: str,
    occurred_at: datetime,
    actor_id: str,
    action: str,
    subject: str,
    outcome: str,
    details: dict[str, Any],
) -> str:
    payload = {
        "previous_hash": previous_hash,
        "occurred_at": occurred_at.isoformat(),
        "actor_id": actor_id,
        "action": action,
        "subject": subject,
        "outcome": outcome,
        "details": details,
    }
    return "sha256:" + sha256(canonicalize_content(payload)).hexdigest()


def verify_audit_entries(entries: list[Any]) -> bool:
    """Vérifie la chaîne de hachage d'une séquence d'entrées d'audit ordonnée."""
    previous = GENESIS_AUDIT_HASH
    for entry in entries:
        if entry.previous_hash != previous:
            return False
        expected = compute_audit_entry_hash(
            previous_hash=previous,
            occurred_at=entry.occurred_at,
            actor_id=entry.actor_id,
            action=entry.action,
            subject=entry.subject,
            outcome=entry.outcome,
            details=entry.details,
        )
        if entry.entry_hash != expected:
            return False
        previous = entry.entry_hash
    return True
