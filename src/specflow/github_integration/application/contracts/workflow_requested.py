from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from ...domain.model import IssueIntake


class RepositoryContract(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", frozen=True)

    id: int = Field(gt=0)
    full_name: str = Field(min_length=1, max_length=200)
    default_branch: str = Field(min_length=1, max_length=255)
    installation_id: int = Field(gt=0)
    app_id: int | None = Field(default=None, gt=0)


class IssueContract(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", frozen=True)

    id: int = Field(gt=0)
    number: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=1024)
    body: str = Field(max_length=65536)
    author_login: str = Field(min_length=1, max_length=100)
    labels: list[str] = Field(max_length=100)
    state: Literal["open", "closed"]
    html_url: str = Field(min_length=1, max_length=2048)
    created_at: datetime
    updated_at: datetime
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    untrusted: Literal[True] = True


class ActivationContract(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid", frozen=True)

    label: str = Field(min_length=1, max_length=100)
    rule: Literal["label-opt-in"] = "label-opt-in"
    policy_version: str = Field(min_length=1, max_length=50)


class WorkflowRequestedV1(BaseModel):
    """Contrat versionné `WorkflowRequested` v1 écrit dans l'outbox (M1).

    Sérialisation JSON en camelCase ; jamais de secret ; contenu d'Issue marqué non fiable.
    """

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
    )

    event_id: UUID
    event_type: Literal["WorkflowRequested"] = "WorkflowRequested"
    schema_version: Literal["1"] = "1"
    occurred_at: datetime
    idempotency_key: str = Field(min_length=1, max_length=200)
    correlation_id: str = Field(min_length=1, max_length=128)
    intake_id: UUID
    source: Literal["github"] = "github"
    delivery_id: str = Field(min_length=1, max_length=128)
    repository: RepositoryContract
    issue: IssueContract
    activation: ActivationContract

    @classmethod
    def from_intake(
        cls,
        *,
        intake: IssueIntake,
        event_id: UUID,
        occurred_at: datetime,
        correlation_id: str,
        app_id: int | None,
    ) -> WorkflowRequestedV1:
        issue = intake.issue
        repository = intake.repository
        return cls(
            event_id=event_id,
            occurred_at=occurred_at,
            idempotency_key=intake.idempotency_key,
            correlation_id=correlation_id,
            intake_id=intake.id.value,
            delivery_id=intake.source_delivery_id.value,
            repository=RepositoryContract(
                id=repository.repository_id.value,
                full_name=repository.full_name,
                default_branch=repository.default_branch,
                installation_id=repository.installation_id.value,
                app_id=app_id,
            ),
            issue=IssueContract(
                id=issue.issue_id.value,
                number=issue.number.value,
                title=issue.title,
                body=issue.body,
                author_login=issue.author_login,
                labels=list(issue.labels),
                state=issue.state,  # type: ignore[arg-type]
                html_url=issue.html_url,
                created_at=issue.created_at,
                updated_at=issue.updated_at,
                content_hash=issue.content_hash().value,
                untrusted=True,
            ),
            activation=ActivationContract(
                label=intake.activation.label.value,
                policy_version=intake.activation.policy_version,
            ),
        )

    def to_outbox_payload(self) -> dict[str, object]:
        """Payload JSON-compatible à stocker dans outbox_events.payload."""
        return self.model_dump(mode="json", by_alias=True)
