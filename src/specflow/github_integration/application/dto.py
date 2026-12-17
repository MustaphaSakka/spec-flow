from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from ..domain.value_objects import (
    DeliveryId,
    InstallationId,
    IntakeId,
    IssueSnapshot,
    PayloadHash,
    RepositoryId,
)


@dataclass(frozen=True, slots=True)
class RawWebhookRequest:
    """Requête webhook brute transmise par l'adaptateur entrant (avant tout parsing applicatif)."""

    raw_body: bytes
    signature: str | None = None
    event_type: str | None = None
    delivery_id: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    correlation_id: str | None = None
    trace_id: str | None = None


@dataclass(frozen=True, slots=True)
class DecodedWebhook:
    """Événement GitHub validé/normalisé par le port de décodage."""

    event_type: str
    delivery_id: DeliveryId
    payload_hash: PayloadHash
    action: str | None = None
    repository_id: RepositoryId | None = None
    repository_full_name: str | None = None
    installation_id: InstallationId | None = None
    issue: IssueSnapshot | None = None
    target_type: str | None = None
    target_application_id: int | None = None


class ResultOutcome(StrEnum):
    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    IGNORED = "ignored"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class ReceiveWebhookResult:
    outcome: ResultOutcome
    intake_id: IntakeId | None = None
    reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class InsertIntakeResult:
    created: bool
    existing_intake_id: IntakeId | None = None
