from __future__ import annotations

from typing import Protocol

from ...domain.model import IssueIntake, RegisteredRepository, WebhookDelivery
from ...domain.value_objects import DeliveryId, RepositoryId
from ..contracts.workflow_requested import WorkflowRequestedV1
from ..dto import DecodedWebhook, InsertIntakeResult, RawWebhookRequest


class SignatureVerifier(Protocol):
    """Vérifie la signature HMAC SHA-256 du corps brut."""

    def verify(self, signature: str | None, raw_body: bytes) -> bool: ...


class SecretProvider(Protocol):
    """Fournit un secret par nom (sans jamais l'exposer dans les logs)."""

    def get(self, name: str) -> str | None: ...


class GitHubWebhookDecoder(Protocol):
    """Valide les en-têtes/payload et produit un événement normalisé."""

    def decode(self, request: RawWebhookRequest) -> DecodedWebhook: ...


class RepositoryRegistry(Protocol):
    """Registre des dépôts GitHub autorisés."""

    def find_by_repository_id(self, repository_id: RepositoryId) -> RegisteredRepository | None: ...


class WebhookDeliveryRepository(Protocol):
    """Persistance des livraisons webhook."""

    def acquire_lock(self, delivery_id: DeliveryId) -> None:
        """Sérialise le traitement d'une même livraison dans la transaction courante."""
        ...

    def find_by_id(self, delivery_id: DeliveryId) -> WebhookDelivery | None: ...

    def insert(self, delivery: WebhookDelivery) -> None: ...


class IssueIntakeRepository(Protocol):
    """Persistance des intakes d'Issue."""

    def insert_if_absent(self, intake: IssueIntake) -> InsertIntakeResult: ...


class OutboxRepository(Protocol):
    """Écriture des événements durables dans l'outbox du module."""

    def append(self, event: WorkflowRequestedV1) -> None: ...


class UnitOfWork(Protocol):
    """Frontière transactionnelle unique pour livraison, intake et outbox."""

    @property
    def deliveries(self) -> WebhookDeliveryRepository: ...

    @property
    def intakes(self) -> IssueIntakeRepository: ...

    @property
    def outbox(self) -> OutboxRepository: ...

    def begin(self) -> None: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...


class UnitOfWorkFactory(Protocol):
    """Fabrique une unité de travail par requête."""

    def create(self) -> UnitOfWork: ...


class StructuredLogger(Protocol):
    """Journalisation structurée (les champs passés doivent être sûrs/non sensibles)."""

    def info(self, event: str, **fields: object) -> None: ...

    def warning(self, event: str, **fields: object) -> None: ...

    def error(self, event: str, **fields: object) -> None: ...

    def security(self, event: str, **fields: object) -> None: ...


class OutboxPublisher(Protocol):
    """Port réservé (M2+) — non implémenté/non consommé en M1."""

    def publish_pending(self, limit: int = 100) -> int: ...
