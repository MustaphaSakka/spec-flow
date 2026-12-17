from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol
from uuid import UUID

ENVELOPE_VERSION = "1"


class EventDeliveryError(Exception):
    """Erreur de base du module Event Delivery."""


class LeaseLostError(EventDeliveryError):
    """Le worker a perdu son lease ; la transaction complète doit être annulée."""


class TransientMessageError(EventDeliveryError):
    """Erreur temporaire : le message doit être retenté avec backoff."""


class PermanentMessageError(EventDeliveryError):
    """Erreur définitive : le message doit être isolé en Dead Letter Queue."""


class ReplayConflictError(EventDeliveryError):
    """Clé d'idempotence de rejeu réutilisée pour une autre DLQ ou un autre acteur."""


@dataclass(frozen=True, slots=True)
class EventEnvelope:
    envelope_version: str
    source_module: str
    event_id: UUID
    event_type: str
    schema_version: str
    occurred_at: datetime
    aggregate_type: str
    aggregate_id: UUID
    idempotency_key: str
    correlation_id: str
    payload: dict[str, Any]
    causation_id: str | None = None

    def __post_init__(self) -> None:
        if self.envelope_version != ENVELOPE_VERSION:
            raise ValueError("unsupported envelope version")
        for field_name in ("source_module", "event_type", "schema_version", "aggregate_type", "idempotency_key"):
            if not getattr(self, field_name):
                raise ValueError(f"{field_name} must be non-empty")
        if not self.correlation_id:
            raise ValueError("correlation_id must be non-empty")


class InboxStatus(StrEnum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    PROCESSED = "PROCESSED"
    DEAD_LETTERED = "DEAD_LETTERED"


@dataclass(frozen=True, slots=True)
class InboxMessage:
    id: UUID
    consumer_name: str
    envelope: EventEnvelope
    status: InboxStatus
    attempts: int
    max_attempts: int
    received_at: datetime
    next_attempt_at: datetime
    lease_owner: str | None = None
    lease_epoch: int = 0
    lease_expires_at: datetime | None = None
    last_error_code: str | None = None
    processed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class LeaseContext:
    inbox_id: UUID
    owner: str
    epoch: int


@dataclass(frozen=True, slots=True)
class Subscription:
    consumer_name: str
    max_attempts: int = 5

    def __post_init__(self) -> None:
        if not self.consumer_name or self.max_attempts <= 0:
            raise ValueError("subscription requires consumer_name and positive max_attempts")


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    base_seconds: float = 1.0
    cap_seconds: float = 300.0
    max_attempts: int = 5
    jitter_ratio: float = 0.2

    def __post_init__(self) -> None:
        if self.base_seconds <= 0 or self.cap_seconds < self.base_seconds:
            raise ValueError("invalid retry delays")
        if self.max_attempts <= 0 or not 0.0 <= self.jitter_ratio <= 1.0:
            raise ValueError("invalid retry policy")

    def delay_seconds(self, attempts: int, rng: random.Random) -> float:
        exponent = max(0, attempts - 1)
        base_delay = min(self.cap_seconds, self.base_seconds * (2**exponent))
        jitter = base_delay * rng.uniform(-self.jitter_ratio, self.jitter_ratio)
        return float(max(0.0, base_delay + jitter))


class InboxParticipant(Protocol):
    """Participation transactionnelle du consommateur à l'inbox (dernière instruction avant commit)."""

    def mark_processed(self, message_id: UUID, lease_owner: str, lease_epoch: int, processed_at: datetime) -> bool: ...


class MessageHandler(Protocol):
    """Handler métier d'un message d'inbox ; il gère sa propre transaction et appelle InboxParticipant."""

    def handle(self, message: InboxMessage, lease: LeaseContext) -> None: ...
