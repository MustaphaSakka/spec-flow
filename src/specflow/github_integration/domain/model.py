from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from . import reasons
from .activation import ActivationDecision
from .errors import InvalidDomainStateError, InvalidValueError
from .value_objects import (
    CorrelationId,
    DeliveryId,
    InstallationId,
    IntakeId,
    IssueSnapshot,
    LabelName,
    PayloadHash,
    RepositoryId,
    RepositoryRef,
    ensure_aware_datetime,
)

_EVENT_TYPE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_ACTION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


class DeliveryOutcome(StrEnum):
    ACCEPTED_FOR_WORKFLOW = "ACCEPTED_FOR_WORKFLOW"
    IGNORED = "IGNORED"
    DUPLICATE = "DUPLICATE"
    REJECTED_POLICY = "REJECTED_POLICY"
    REJECTED_AUTH = "REJECTED_AUTH"


class IntakeStatus(StrEnum):
    ACCEPTED_FOR_WORKFLOW = "ACCEPTED_FOR_WORKFLOW"


@dataclass(frozen=True, slots=True)
class RegisteredRepository:
    """Configuration autorisée d'un dépôt GitHub."""

    repository_id: RepositoryId
    installation_id: InstallationId
    full_name: str
    default_branch: str
    activation_label: LabelName
    active: bool
    policy_version: str
    push_remote_url: str | None = None
    pr_enabled: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.active, bool):
            raise InvalidValueError("active must be a boolean")
        if not isinstance(self.pr_enabled, bool):
            raise InvalidValueError("pr_enabled must be a boolean")
        if self.push_remote_url is not None:
            if (
                not isinstance(self.push_remote_url, str)
                or not self.push_remote_url
                or len(self.push_remote_url) > 1000
                or any(ord(ch) < 32 for ch in self.push_remote_url)
            ):
                raise InvalidValueError("push_remote_url must be a safe bounded location")
        if not isinstance(self.policy_version, str) or not 1 <= len(self.policy_version) <= 50:
            raise InvalidValueError("policy_version must be a string of length 1..50")
        if not isinstance(self.activation_label, LabelName):
            raise InvalidValueError("activation_label must be a LabelName")
        # Réutilise la validation des value objects de référence.
        RepositoryRef(
            repository_id=self.repository_id,
            installation_id=self.installation_id,
            full_name=self.full_name,
            default_branch=self.default_branch,
        )

    def to_repository_ref(self) -> RepositoryRef:
        return RepositoryRef(
            repository_id=self.repository_id,
            installation_id=self.installation_id,
            full_name=self.full_name,
            default_branch=self.default_branch,
        )


@dataclass(frozen=True, slots=True)
class WebhookDelivery:
    """Enregistrement d'une livraison webhook authentifiée et de son résultat terminal."""

    delivery_id: DeliveryId
    event_type: str
    payload_hash: PayloadHash
    received_at: datetime
    outcome: DeliveryOutcome
    action: str | None = None
    repository_id: RepositoryId | None = None
    installation_id: InstallationId | None = None
    reason_code: str | None = None
    intake_id: IntakeId | None = None
    processed_at: datetime | None = None
    correlation_id: CorrelationId | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.delivery_id, DeliveryId):
            raise InvalidValueError("delivery_id must be a DeliveryId")
        if not isinstance(self.event_type, str) or _EVENT_TYPE_RE.fullmatch(self.event_type) is None:
            raise InvalidValueError("event_type must be a safe event identifier")
        if not isinstance(self.payload_hash, PayloadHash):
            raise InvalidValueError("payload_hash must be a PayloadHash")
        ensure_aware_datetime(self.received_at, "received_at")
        if self.processed_at is not None:
            ensure_aware_datetime(self.processed_at, "processed_at")
        if not isinstance(self.outcome, DeliveryOutcome):
            raise InvalidValueError("outcome must be a DeliveryOutcome")
        if self.action is not None and (not isinstance(self.action, str) or _ACTION_RE.fullmatch(self.action) is None):
            raise InvalidValueError("action must be a safe identifier when provided")
        if self.reason_code is not None:
            reasons.validate_reason_code(self.reason_code)
        if self.outcome is DeliveryOutcome.ACCEPTED_FOR_WORKFLOW and self.intake_id is None:
            raise InvalidDomainStateError("an accepted delivery must reference an intake")
        if self.outcome is not DeliveryOutcome.ACCEPTED_FOR_WORKFLOW and self.reason_code is None:
            raise InvalidDomainStateError("a non-accepted delivery must carry a reason_code")


@dataclass(frozen=True, slots=True)
class IssueIntake:
    """Issue activée, normalisée et prête pour une demande de workflow."""

    id: IntakeId
    repository: RepositoryRef
    issue: IssueSnapshot
    activation: ActivationDecision
    source_delivery_id: DeliveryId
    created_at: datetime
    status: IntakeStatus = IntakeStatus.ACCEPTED_FOR_WORKFLOW

    def __post_init__(self) -> None:
        if not isinstance(self.id, IntakeId):
            raise InvalidValueError("id must be an IntakeId")
        if not isinstance(self.repository, RepositoryRef):
            raise InvalidValueError("repository must be a RepositoryRef")
        if not isinstance(self.issue, IssueSnapshot):
            raise InvalidValueError("issue must be an IssueSnapshot")
        if not isinstance(self.activation, ActivationDecision):
            raise InvalidValueError("activation must be an ActivationDecision")
        if not isinstance(self.source_delivery_id, DeliveryId):
            raise InvalidValueError("source_delivery_id must be a DeliveryId")
        ensure_aware_datetime(self.created_at, "created_at")
        if not isinstance(self.status, IntakeStatus):
            raise InvalidValueError("status must be an IntakeStatus")
        if not self.activation.activated:
            raise InvalidDomainStateError("an intake requires an activated decision")
        if self.issue.state != "open":
            raise InvalidDomainStateError("an intake requires an open issue")
        if self.activation.label.value not in self.issue.labels:
            raise InvalidDomainStateError("an intake requires the activation label on the issue")

    @property
    def idempotency_key(self) -> str:
        return f"github:issue:{self.repository.repository_id.value}:{self.issue.number.value}"
