from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, and_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping

from ....application.contracts.workflow_requested import WorkflowRequestedV1
from ....application.dto import InsertIntakeResult
from ....domain.model import (
    DeliveryOutcome,
    IntakeStatus,
    IssueIntake,
    RegisteredRepository,
    WebhookDelivery,
)
from ....domain.value_objects import (
    CorrelationId,
    DeliveryId,
    InstallationId,
    IntakeId,
    LabelName,
    PayloadHash,
    RepositoryId,
)
from .tables import (
    issue_intakes,
    outbox_events,
    registered_repositories,
    webhook_deliveries,
)


def _require_datetime(value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("expected datetime from database")
    return value


def _optional_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    return _require_datetime(value)


def _row_to_delivery(row: RowMapping) -> WebhookDelivery:
    repository_value = row["repository_id"]
    installation_value = row["installation_id"]
    intake_value = row["intake_id"]
    return WebhookDelivery(
        delivery_id=DeliveryId(str(row["delivery_id"])),
        event_type=str(row["event_type"]),
        payload_hash=PayloadHash(str(row["payload_hash"])),
        received_at=_require_datetime(row["received_at"]),
        outcome=DeliveryOutcome(str(row["outcome"])),
        action=str(row["action"]) if row["action"] is not None else None,
        repository_id=RepositoryId(int(repository_value)) if repository_value is not None else None,
        installation_id=InstallationId(int(installation_value)) if installation_value is not None else None,
        reason_code=str(row["reason_code"]) if row["reason_code"] is not None else None,
        intake_id=IntakeId(UUID(str(intake_value))) if intake_value is not None else None,
        processed_at=_optional_datetime(row["processed_at"]),
        correlation_id=CorrelationId(str(row["correlation_id"])) if row["correlation_id"] is not None else None,
    )


def _row_to_registered_repository(row: RowMapping) -> RegisteredRepository:
    return RegisteredRepository(
        repository_id=RepositoryId(int(row["repository_id"])),
        installation_id=InstallationId(int(row["installation_id"])),
        full_name=str(row["full_name"]),
        default_branch=str(row["default_branch"]),
        activation_label=LabelName(str(row["activation_label"])),
        active=bool(row["active"]),
        policy_version=str(row["policy_version"]),
        push_remote_url=str(row["push_remote_url"]) if row.get("push_remote_url") is not None else None,
        pr_enabled=bool(row.get("pr_enabled", True)),
    )


class SqlAlchemyWebhookDeliveryRepository:
    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    def acquire_lock(self, delivery_id: DeliveryId) -> None:
        digest = hashlib.sha256(f"delivery:{delivery_id.value}".encode()).digest()
        lock_key = int.from_bytes(digest[:8], "big", signed=True)
        self._conn.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})

    def find_by_id(self, delivery_id: DeliveryId) -> WebhookDelivery | None:
        row = (
            self._conn.execute(select(webhook_deliveries).where(webhook_deliveries.c.delivery_id == delivery_id.value))
            .mappings()
            .first()
        )
        if row is None:
            return None
        return _row_to_delivery(row)

    def insert(self, delivery: WebhookDelivery) -> None:
        self._conn.execute(
            pg_insert(webhook_deliveries).values(
                delivery_id=delivery.delivery_id.value,
                event_type=delivery.event_type,
                action=delivery.action,
                repository_id=delivery.repository_id.value if delivery.repository_id is not None else None,
                installation_id=delivery.installation_id.value if delivery.installation_id is not None else None,
                payload_hash=delivery.payload_hash.value,
                outcome=delivery.outcome.value,
                reason_code=delivery.reason_code,
                intake_id=delivery.intake_id.value if delivery.intake_id is not None else None,
                received_at=delivery.received_at,
                processed_at=delivery.processed_at,
                correlation_id=delivery.correlation_id.value if delivery.correlation_id is not None else None,
            )
        )


class SqlAlchemyIssueIntakeRepository:
    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    def insert_if_absent(self, intake: IssueIntake) -> InsertIntakeResult:
        statement = (
            pg_insert(issue_intakes)
            .values(
                id=intake.id.value,
                repository_id=intake.repository.repository_id.value,
                issue_number=intake.issue.number.value,
                idempotency_key=intake.idempotency_key,
                issue_snapshot=intake.issue.to_persistence_dict(),
                activation_label=intake.activation.label.value,
                policy_version=intake.activation.policy_version,
                source_delivery_id=intake.source_delivery_id.value,
                status=IntakeStatus.ACCEPTED_FOR_WORKFLOW.value,
                created_at=intake.created_at,
            )
            .on_conflict_do_nothing(index_elements=[issue_intakes.c.repository_id, issue_intakes.c.issue_number])
            .returning(issue_intakes.c.id)
        )
        inserted = self._conn.execute(statement).first()
        if inserted is not None:
            return InsertIntakeResult(created=True)

        existing = (
            self._conn.execute(
                select(issue_intakes.c.id).where(
                    and_(
                        issue_intakes.c.repository_id == intake.repository.repository_id.value,
                        issue_intakes.c.issue_number == intake.issue.number.value,
                    )
                )
            )
            .mappings()
            .first()
        )
        if existing is None:
            existing = (
                self._conn.execute(
                    select(issue_intakes.c.id).where(issue_intakes.c.idempotency_key == intake.idempotency_key)
                )
                .mappings()
                .first()
            )
        if existing is None:
            raise RuntimeError("intake conflict could not be resolved to an existing record")
        return InsertIntakeResult(created=False, existing_intake_id=IntakeId(UUID(str(existing["id"]))))


class SqlAlchemyOutboxRepository:
    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    def append(self, event: WorkflowRequestedV1) -> None:
        self._conn.execute(
            pg_insert(outbox_events).values(
                id=event.event_id,
                aggregate_type="issue_intake",
                aggregate_id=event.intake_id,
                event_type=event.event_type,
                schema_version=event.schema_version,
                payload=event.to_outbox_payload(),
                occurred_at=event.occurred_at,
                published_at=None,
                attempts=0,
            )
        )


class SqlAlchemyRepositoryRegistry:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def find_by_repository_id(self, repository_id: RepositoryId) -> RegisteredRepository | None:
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(registered_repositories).where(
                        registered_repositories.c.repository_id == repository_id.value
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        return _row_to_registered_repository(row)


def seed_registered_repositories(
    engine: Engine,
    repositories: list[RegisteredRepository],
    *,
    now: datetime,
) -> None:
    """Upsert idempotent des dépôts autorisés (seed/config M1, sans API d'administration)."""
    if not repositories:
        return
    with engine.begin() as connection:
        for repository in repositories:
            values = {
                "repository_id": repository.repository_id.value,
                "installation_id": repository.installation_id.value,
                "full_name": repository.full_name,
                "default_branch": repository.default_branch,
                "activation_label": repository.activation_label.value,
                "active": repository.active,
                "policy_version": repository.policy_version,
                "push_remote_url": repository.push_remote_url,
                "pr_enabled": repository.pr_enabled,
                "created_at": now,
                "updated_at": now,
            }
            statement = (
                pg_insert(registered_repositories)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=[registered_repositories.c.repository_id],
                    set_={
                        "installation_id": values["installation_id"],
                        "full_name": values["full_name"],
                        "default_branch": values["default_branch"],
                        "activation_label": values["activation_label"],
                        "active": values["active"],
                        "policy_version": values["policy_version"],
                        "push_remote_url": values["push_remote_url"],
                        "pr_enabled": values["pr_enabled"],
                        "updated_at": now,
                    },
                )
            )
            connection.execute(statement)


class SqlAlchemyGitHubRepositoryRegistryAdapter:
    """Adapte le registre GitHub (RepositoryId) au port sortant par identifiant entier."""

    def __init__(self, engine: Engine) -> None:
        self._registry = SqlAlchemyRepositoryRegistry(engine)

    def find_by_repository_id(self, repository_id: int) -> RegisteredRepository | None:
        if repository_id <= 0:
            return None
        return self._registry.find_by_repository_id(RepositoryId(repository_id))
