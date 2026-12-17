from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from specflow.github_integration.adapters.inbound.github.decoder import GitHubWebhookDecoder
from specflow.github_integration.adapters.outbound.security.hmac import HmacSignatureVerifier
from specflow.github_integration.application.contracts.workflow_requested import WorkflowRequestedV1
from specflow.github_integration.application.dto import (
    DecodedWebhook,
    InsertIntakeResult,
    RawWebhookRequest,
)
from specflow.github_integration.application.use_case import ReceiveGitHubWebhookUseCase
from specflow.github_integration.domain.errors import InvalidValueError
from specflow.github_integration.domain.model import (
    IssueIntake,
    RegisteredRepository,
    WebhookDelivery,
)
from specflow.github_integration.domain.value_objects import (
    DeliveryId,
    InstallationId,
    IntakeId,
    LabelName,
    RepositoryId,
)

FIXED_NOW = datetime(2026, 12, 17, 15, 0, tzinfo=UTC)
DEFAULT_SECRET = "test-webhook-secret"


class FixedClock:
    def __init__(self, now: datetime = FIXED_NOW) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now


class SequenceIdGenerator:
    def __init__(self, start: int = 1) -> None:
        self._next = start
        self.values: list[UUID] = []

    def new_uuid(self) -> UUID:
        value = UUID(int=self._next)
        self._next += 1
        self.values.append(value)
        return value


class RecordingLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str, dict[str, object]]] = []

    def info(self, event: str, **fields: object) -> None:
        self.records.append(("info", event, dict(fields)))

    def warning(self, event: str, **fields: object) -> None:
        self.records.append(("warning", event, dict(fields)))

    def error(self, event: str, **fields: object) -> None:
        self.records.append(("error", event, dict(fields)))

    def security(self, event: str, **fields: object) -> None:
        self.records.append(("security", event, dict(fields)))


class FakeRepositoryRegistry:
    def __init__(self, repositories: list[RegisteredRepository] | None = None) -> None:
        self.repositories = {repo.repository_id.value: repo for repo in (repositories or [])}

    def find_by_repository_id(self, repository_id: RepositoryId) -> RegisteredRepository | None:
        return self.repositories.get(repository_id.value)


@dataclass
class FakeStore:
    deliveries: dict[str, WebhookDelivery] = field(default_factory=dict)
    intakes: dict[tuple[int, int], IssueIntake] = field(default_factory=dict)
    outbox: list[WorkflowRequestedV1] = field(default_factory=list)


class _FakeDeliveryRepository:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    def acquire_lock(self, delivery_id: DeliveryId) -> None:
        self._uow.locks.append(delivery_id.value)

    def find_by_id(self, delivery_id: DeliveryId) -> WebhookDelivery | None:
        for delivery in reversed(self._uow.staged_deliveries):
            if delivery.delivery_id == delivery_id:
                return delivery
        return self._uow.store.deliveries.get(delivery_id.value)

    def insert(self, delivery: WebhookDelivery) -> None:
        self._uow.staged_deliveries.append(delivery)


class _FakeIntakeRepository:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    def insert_if_absent(self, intake: IssueIntake) -> InsertIntakeResult:
        key = (intake.repository.repository_id.value, intake.issue.number.value)
        staged = self._uow.staged_intakes.get(key)
        if staged is not None:
            return InsertIntakeResult(created=False, existing_intake_id=staged.id)
        existing = self._uow.store.intakes.get(key)
        if existing is not None:
            return InsertIntakeResult(created=False, existing_intake_id=existing.id)
        self._uow.staged_intakes[key] = intake
        return InsertIntakeResult(created=True)


class _FakeOutboxRepository:
    def __init__(self, uow: FakeUnitOfWork) -> None:
        self._uow = uow

    def append(self, event: WorkflowRequestedV1) -> None:
        if self._uow.fail_on_outbox:
            raise RuntimeError("simulated outbox failure")
        self._uow.staged_outbox.append(event)


class FakeUnitOfWork:
    def __init__(self, store: FakeStore, *, fail_on_outbox: bool = False, fail_on_commit: bool = False) -> None:
        self.store = store
        self.fail_on_outbox = fail_on_outbox
        self.fail_on_commit = fail_on_commit
        self.staged_deliveries: list[WebhookDelivery] = []
        self.staged_intakes: dict[tuple[int, int], IssueIntake] = {}
        self.staged_outbox: list[WorkflowRequestedV1] = []
        self.locks: list[str] = []
        self.begun = False
        self.committed = False
        self.rolled_back = False
        self._deliveries = _FakeDeliveryRepository(self)
        self._intakes = _FakeIntakeRepository(self)
        self._outbox = _FakeOutboxRepository(self)

    def begin(self) -> None:
        self.begun = True

    def commit(self) -> None:
        if self.fail_on_commit:
            raise RuntimeError("simulated commit failure")
        for delivery in self.staged_deliveries:
            self.store.deliveries[delivery.delivery_id.value] = delivery
        for key, intake in self.staged_intakes.items():
            self.store.intakes[key] = intake
        self.store.outbox.extend(self.staged_outbox)
        self.staged_deliveries.clear()
        self.staged_intakes.clear()
        self.staged_outbox.clear()
        self.committed = True

    def rollback(self) -> None:
        self.staged_deliveries.clear()
        self.staged_intakes.clear()
        self.staged_outbox.clear()
        self.rolled_back = True

    @property
    def deliveries(self) -> _FakeDeliveryRepository:
        return self._deliveries

    @property
    def intakes(self) -> _FakeIntakeRepository:
        return self._intakes

    @property
    def outbox(self) -> _FakeOutboxRepository:
        return self._outbox


class FakeUnitOfWorkFactory:
    def __init__(self) -> None:
        self.store = FakeStore()
        self.fail_on_outbox = False
        self.fail_on_commit = False
        self.created: list[FakeUnitOfWork] = []

    def create(self) -> FakeUnitOfWork:
        uow = FakeUnitOfWork(
            self.store,
            fail_on_outbox=self.fail_on_outbox,
            fail_on_commit=self.fail_on_commit,
        )
        self.created.append(uow)
        return uow


class SpyDecoder:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.calls = 0
        self._inner = GitHubWebhookDecoder()
        self._error = error

    def decode(self, request: RawWebhookRequest) -> DecodedWebhook:
        self.calls += 1
        if self._error is not None:
            raise self._error
        return self._inner.decode(request)


class FixedVerifier:
    def __init__(self, result: bool) -> None:
        self.result = result
        self.calls = 0
        self.order: list[str] | None = None

    def verify(self, signature: str | None, raw_body: bytes) -> bool:
        self.calls += 1
        if self.order is not None:
            self.order.append("verify")
        return self.result


def make_registered_repository(**overrides: Any) -> RegisteredRepository:
    values: dict[str, Any] = {
        "repository_id": RepositoryId(123456789),
        "installation_id": InstallationId(987654),
        "full_name": "org/repo",
        "default_branch": "main",
        "activation_label": LabelName("specflow"),
        "active": True,
        "policy_version": "1",
    }
    values.update(overrides)
    if isinstance(values["activation_label"], str):
        values["activation_label"] = LabelName(values["activation_label"])
    return RegisteredRepository(**values)


def make_issue_payload(**overrides: Any) -> dict[str, Any]:
    issue: dict[str, Any] = {
        "id": 555666,
        "number": 42,
        "title": "Fix the widget",
        "body": "Some details about the widget",
        "user": {"login": "octocat"},
        "labels": [{"name": "specflow"}],
        "state": "open",
        "html_url": "https://github.com/org/repo/issues/42",
        "created_at": "2026-12-17T14:00:00Z",
        "updated_at": "2026-12-17T15:03:00Z",
    }
    issue.update(overrides.pop("issue", {}))
    payload: dict[str, Any] = {
        "action": "labeled",
        "repository": {
            "id": 123456789,
            "full_name": "org/repo",
            "default_branch": "main",
        },
        "installation": {"id": 987654},
        "issue": issue,
    }
    payload.update(overrides)
    return payload


def issue_body_bytes(payload: dict[str, Any] | None = None) -> bytes:
    return json.dumps(payload if payload is not None else make_issue_payload()).encode("utf-8")


def sign_body(secret: str, body: bytes) -> str:
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def make_raw_request(
    *,
    secret: str = DEFAULT_SECRET,
    payload: dict[str, Any] | None = None,
    raw_body: bytes | None = None,
    event_type: str | None = "issues",
    delivery_id: str | None = "72d3162e-cc78-11e3-81ab-4c9367dc0958",
    target_type: str | None = None,
    target_id: str | None = None,
    signature: str | None = None,
    correlation_id: str | None = "corr-1",
    trace_id: str | None = None,
    sign: bool = True,
) -> RawWebhookRequest:
    body = raw_body if raw_body is not None else issue_body_bytes(payload)
    if signature is None and sign:
        signature = sign_body(secret, body)
    return RawWebhookRequest(
        raw_body=body,
        signature=signature,
        event_type=event_type,
        delivery_id=delivery_id,
        target_type=target_type,
        target_id=target_id,
        correlation_id=correlation_id,
        trace_id=trace_id,
    )


@dataclass
class Harness:
    use_case: ReceiveGitHubWebhookUseCase
    factory: FakeUnitOfWorkFactory
    registry: FakeRepositoryRegistry
    logger: Any
    ids: SequenceIdGenerator
    clock: FixedClock
    decoder: SpyDecoder


def make_harness(
    *,
    repositories: list[RegisteredRepository] | None = None,
    app_id: int | None = None,
    secret: str = DEFAULT_SECRET,
    previous_secret: str | None = None,
    decoder_error: Exception | None = None,
    verifier: HmacSignatureVerifier | FixedVerifier | None = None,
    logger: Any = None,
) -> Harness:
    factory = FakeUnitOfWorkFactory()
    registry = FakeRepositoryRegistry(repositories if repositories is not None else [make_registered_repository()])
    active_logger = logger if logger is not None else RecordingLogger()
    ids = SequenceIdGenerator()
    clock = FixedClock()
    decoder = SpyDecoder(error=decoder_error)
    signature_verifier = verifier if verifier is not None else HmacSignatureVerifier(secret, previous_secret)
    use_case = ReceiveGitHubWebhookUseCase(
        signature_verifier=signature_verifier,
        decoder=decoder,
        repository_registry=registry,
        uow_factory=factory,
        clock=clock,
        id_generator=ids,
        logger=active_logger,
        app_id=app_id,
    )
    return Harness(
        use_case=use_case,
        factory=factory,
        registry=registry,
        logger=active_logger,
        ids=ids,
        clock=clock,
        decoder=decoder,
    )


def make_intake(**overrides: Any) -> IssueIntake:
    """Construit un IssueIntake valide via le décodeur + une décision d'activation."""
    from specflow.github_integration.domain.activation import ActivationPolicy

    raw = make_raw_request()
    decoded = GitHubWebhookDecoder().decode(raw)
    assert decoded.issue is not None
    decision = ActivationPolicy(activation_label=LabelName("specflow"), policy_version="1").evaluate(
        event_type="issues", action="labeled", issue=decoded.issue
    )
    repository = make_registered_repository().to_repository_ref()
    values: dict[str, Any] = {
        "id": IntakeId(UUID(int=99)),
        "repository": repository,
        "issue": decoded.issue,
        "activation": decision,
        "source_delivery_id": DeliveryId("72d3162e-cc78-11e3-81ab-4c9367dc0958"),
        "created_at": FIXED_NOW,
    }
    values.update(overrides)
    return IssueIntake(**values)


__all__ = [
    "DEFAULT_SECRET",
    "FIXED_NOW",
    "FakeRepositoryRegistry",
    "FakeStore",
    "FakeUnitOfWork",
    "FakeUnitOfWorkFactory",
    "FixedClock",
    "FixedVerifier",
    "Harness",
    "InvalidValueError",
    "RecordingLogger",
    "SequenceIdGenerator",
    "SpyDecoder",
    "issue_body_bytes",
    "make_harness",
    "make_intake",
    "make_issue_payload",
    "make_raw_request",
    "make_registered_repository",
    "sign_body",
]
