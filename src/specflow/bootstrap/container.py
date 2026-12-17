from __future__ import annotations

from sqlalchemy import Engine, create_engine

from ..github_integration.adapters.inbound.github.decoder import GitHubWebhookDecoder
from ..github_integration.adapters.outbound.logging.structured import JsonStructuredLogger
from ..github_integration.adapters.outbound.persistence.repositories import SqlAlchemyRepositoryRegistry
from ..github_integration.adapters.outbound.persistence.unit_of_work import SqlAlchemyUnitOfWorkFactory
from ..github_integration.adapters.outbound.security.hmac import HmacSignatureVerifier
from ..github_integration.application.use_case import ReceiveGitHubWebhookUseCase
from ..shared.clock import SystemClock
from ..shared.ids import Uuid4Generator
from .config import Settings


def build_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def build_use_case(settings: Settings, *, engine: Engine | None = None) -> ReceiveGitHubWebhookUseCase:
    db_engine = engine if engine is not None else build_engine(settings.database_url)
    current_secret = settings.github_webhook_secret.get_secret_value()
    previous = (
        settings.github_webhook_secret_previous.get_secret_value()
        if settings.github_webhook_secret_previous is not None
        else None
    )
    return ReceiveGitHubWebhookUseCase(
        signature_verifier=HmacSignatureVerifier(current_secret, previous),
        decoder=GitHubWebhookDecoder(),
        repository_registry=SqlAlchemyRepositoryRegistry(db_engine),
        uow_factory=SqlAlchemyUnitOfWorkFactory(db_engine),
        clock=SystemClock(),
        id_generator=Uuid4Generator(),
        logger=JsonStructuredLogger(),
        app_id=settings.github_app_id,
    )
