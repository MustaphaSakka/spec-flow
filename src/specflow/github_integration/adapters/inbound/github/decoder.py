from __future__ import annotations

import json
import re

from pydantic import ValidationError

from ....application.dto import DecodedWebhook, RawWebhookRequest
from ....application.errors import MalformedWebhookError
from ....domain.errors import InvalidValueError
from ....domain.value_objects import (
    DeliveryId,
    InstallationId,
    IssueId,
    IssueNumber,
    IssueSnapshot,
    PayloadHash,
    RepositoryId,
)
from .payloads import GitHubIssueEventPayload, IssuePayload

_EVENT_TYPE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_TARGET_TYPE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


class GitHubWebhookDecoder:
    """Implémente le port GitHubWebhookDecoder avec Pydantic v2 et un mapping vers le domaine."""

    def decode(self, request: RawWebhookRequest) -> DecodedWebhook:
        event_type = request.event_type
        if not event_type or _EVENT_TYPE_RE.fullmatch(event_type) is None:
            raise MalformedWebhookError("missing or invalid event header")
        delivery_id = self._parse_delivery_id(request.delivery_id)
        payload_hash = PayloadHash.from_bytes(request.raw_body)
        target_type = self._parse_target_type(request.target_type)
        target_application_id = self._parse_target_application_id(request.target_id)

        if event_type != "issues":
            return DecodedWebhook(
                event_type=event_type,
                delivery_id=delivery_id,
                payload_hash=payload_hash,
                target_type=target_type,
                target_application_id=target_application_id,
            )

        try:
            raw_object = json.loads(request.raw_body.decode("utf-8"))
            if not isinstance(raw_object, dict):
                raise MalformedWebhookError("issue payload must be a JSON object")
            payload = GitHubIssueEventPayload.model_validate(raw_object)
            issue = self._to_snapshot(payload.issue)
            repository_id = RepositoryId(payload.repository.id)
            installation_id = InstallationId(payload.installation.id)
        except MalformedWebhookError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError, ValidationError, InvalidValueError, TypeError, ValueError):
            raise MalformedWebhookError("invalid issue webhook payload") from None

        return DecodedWebhook(
            event_type="issues",
            action=payload.action,
            delivery_id=delivery_id,
            payload_hash=payload_hash,
            repository_id=repository_id,
            repository_full_name=payload.repository.full_name,
            installation_id=installation_id,
            issue=issue,
            target_type=target_type,
            target_application_id=target_application_id,
        )

    @staticmethod
    def _parse_delivery_id(value: str | None) -> DeliveryId:
        if not value:
            raise MalformedWebhookError("missing delivery header")
        try:
            return DeliveryId(value)
        except InvalidValueError:
            raise MalformedWebhookError("invalid delivery header") from None

    @staticmethod
    def _parse_target_type(value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if _TARGET_TYPE_RE.fullmatch(value) is None:
            raise MalformedWebhookError("invalid target type header")
        return value

    @staticmethod
    def _parse_target_application_id(value: str | None) -> int | None:
        if value is None or value == "":
            return None
        if not value.isdigit():
            raise MalformedWebhookError("invalid target id header")
        parsed = int(value)
        if parsed <= 0:
            raise MalformedWebhookError("invalid target id header")
        return parsed

    @staticmethod
    def _to_snapshot(payload: IssuePayload) -> IssueSnapshot:
        return IssueSnapshot(
            issue_id=IssueId(payload.id),
            number=IssueNumber(payload.number),
            title=payload.title,
            body=payload.body if payload.body is not None else "",
            author_login=payload.user.login,
            labels=tuple(label.name for label in payload.labels),
            state=payload.state,
            html_url=payload.html_url,
            created_at=payload.created_at,
            updated_at=payload.updated_at,
        )
