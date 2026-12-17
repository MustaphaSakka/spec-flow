from __future__ import annotations

from sqlalchemy import Engine, create_engine

from ...shared.clock import SystemClock
from ...shared.ids import Uuid4Generator
from ..adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from ..adapters.outbound.content.filesystem_store import FileSystemContentStore
from ..adapters.outbound.persistence.uow import SqlAlchemySpecificationUnitOfWorkFactory
from ..adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from ..application.engine import SpecificationEngine
from ..application.ports.outbound import ApprovalGateway, SemanticAnalysisPort
from .config import SpecificationSettings


def build_engine(database_url: str) -> Engine:
    return create_engine(database_url, pool_pre_ping=True)


def build_specification_engine(
    settings: SpecificationSettings,
    *,
    engine: Engine | None = None,
    approval_gateway: ApprovalGateway | None = None,
    semantic_analysis: SemanticAnalysisPort | None = None,
) -> SpecificationEngine:
    db_engine = engine if engine is not None else build_engine(settings.database_url)
    return SpecificationEngine(
        uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(db_engine),
        content_store=FileSystemContentStore(settings.content_store_path),
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=approval_gateway if approval_gateway is not None else InMemoryApprovalGateway(),
        semantic_analysis=semantic_analysis,
        clock=SystemClock(),
        id_generator=Uuid4Generator(),
    )
