from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, func, inspect, select, text, update
from testcontainers.community.postgres import PostgresContainer

from specflow.shared.ids import Uuid4Generator
from specflow.specification.adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from specflow.specification.adapters.outbound.content.filesystem_store import FileSystemContentStore
from specflow.specification.adapters.outbound.persistence.tables import (
    approval_bindings,
    artifacts,
    audit_log,
    outbox_events,
    validation_reports,
)
from specflow.specification.adapters.outbound.persistence.uow import (
    SqlAlchemySpecificationUnitOfWork,
    SqlAlchemySpecificationUnitOfWorkFactory,
)
from specflow.specification.adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from specflow.specification.application.contracts.commands import (
    ApplyApprovalDecisionCommand,
    ArtifactRefModel,
    CreateScopeCommand,
    ProposeArtifactVersionCommand,
    RequestArtifactApprovalCommand,
    RevokeApprovalCommand,
    SubmitForValidationCommand,
)
from specflow.specification.application.dto import ApprovalDecisionData, OutboxEvent
from specflow.specification.application.engine import SpecificationEngine
from specflow.specification.application.errors import VersionConflictError
from specflow.specification.domain.errors import ContentIntegrityError
from specflow.specification.domain.value_objects import (
    ActorKind,
    ApprovalDecisionOutcome,
    ArtifactType,
)
from specification_support import (
    DEFAULT_SCOPE_ID,
    admin_caller,
    caller_model,
    functional_content,
    requirement,
    system_caller,
    technical_content,
)
from support import FIXED_NOW, FixedClock

ROOT = Path(__file__).resolve().parents[2]
SCOPE_ID = DEFAULT_SCOPE_ID


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


@pytest.fixture(scope="module")
def postgres_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine", driver="psycopg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="module")
def migrated_engine(postgres_url: str) -> Iterator[Engine]:
    config = _alembic_config(postgres_url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    engine = create_engine(postgres_url, pool_pre_ping=True)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def db_engine(migrated_engine: Engine) -> Iterator[Engine]:
    tables = (
        "specification.trace_elements, specification.trace_links, specification.external_references, "
        "specification.validation_findings, specification.validation_reports, specification.approval_bindings, "
        "specification.artifact_versions, specification.artifacts, specification.scopes, "
        "specification.sdd_commands, specification.sdd_events, specification.outbox_events, "
        "specification.audit_log"
    )
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE TABLE {tables} RESTART IDENTITY CASCADE"))
    yield migrated_engine


class _RealHarness:
    def __init__(
        self,
        engine: SpecificationEngine,
        db_engine: Engine,
        content_store: FileSystemContentStore,
        gateway: InMemoryApprovalGateway,
    ) -> None:
        self.engine = engine
        self.db_engine = db_engine
        self.content_store = content_store
        self.gateway = gateway


def _make_harness(db_engine: Engine, tmp_path: Path, *, uow_factory: Any = None) -> _RealHarness:
    content_store = FileSystemContentStore(tmp_path / "content")
    gateway = InMemoryApprovalGateway()
    engine = SpecificationEngine(
        uow_factory=uow_factory if uow_factory is not None else SqlAlchemySpecificationUnitOfWorkFactory(db_engine),
        content_store=content_store,
        schema_validator=JsonSchema202012Validator(),
        approval_gateway=gateway,
        clock=FixedClock(),
        id_generator=Uuid4Generator(),
    )
    engine.seed_builtin_configuration()
    return _RealHarness(engine, db_engine, content_store, gateway)


def _create_scope(engine: SpecificationEngine, *, key: str = "pg") -> Any:
    return engine.create_scope(
        CreateScopeCommand(
            scope_id=SCOPE_ID,
            project_key=f"project-{key}",
            change_key=f"change-{key}",
            profile_key="minimal",
            profile_version=1,
            caller=admin_caller(),
            idempotency_key=f"scope-{key}",
        )
    )


def _propose_functional(
    engine: SpecificationEngine,
    *,
    key: str,
    artifact_id: UUID | None = None,
    expected_version: int | None = None,
    content: dict[str, Any] | None = None,
    upstream_refs: list[ArtifactRefModel] | None = None,
    caller: Any = None,
) -> Any:
    return engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=SCOPE_ID,
            artifact_type=ArtifactType.FUNCTIONAL_SPECIFICATION,
            schema_version=1,
            content=content if content is not None else functional_content(),
            caller=caller if caller is not None else caller_model("specification_agent"),
            idempotency_key=f"propose-{key}",
            artifact_id=artifact_id,
            expected_version=expected_version,
            upstream_refs=upstream_refs or [],
        )
    )


def _count(db_engine: Engine, table: Any) -> int:
    with db_engine.connect() as connection:
        return int(connection.execute(select(func.count()).select_from(table)).scalar_one())


def test_migrations_apply_to_blank_database_with_both_schemas(migrated_engine: Engine) -> None:
    inspector = inspect(migrated_engine)
    schemas = set(inspector.get_schema_names())
    assert {"github_integration", "specification"} <= schemas
    spec_tables = set(inspector.get_table_names(schema="specification"))
    assert {
        "scopes",
        "artifacts",
        "artifact_versions",
        "approval_bindings",
        "validation_reports",
        "validation_findings",
        "external_references",
        "trace_links",
        "trace_elements",
        "sdd_commands",
        "sdd_events",
        "outbox_events",
        "audit_log",
        "artifact_type_definitions",
        "artifact_profiles",
        "validation_rule_sets",
    } <= spec_tables
    version_unique = {
        item["name"] for item in inspector.get_unique_constraints("artifact_versions", schema="specification")
    }
    assert {"uq_versions_artifact_number", "uq_versions_artifact_hash"} <= version_unique


def test_full_engine_flow_persists_domain_state_outbox_and_audit(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    scope = _create_scope(harness.engine)
    assert scope.created is True
    result = _propose_functional(harness.engine, key="full")
    assert result.created is True
    # Sequential idempotence with same command key.
    replay = _propose_functional(harness.engine, key="full")
    assert replay == result
    assert _count(db_engine, artifacts) == 1
    validation = harness.engine.submit_for_validation(
        SubmitForValidationCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller_model("specification_agent"),
            idempotency_key="validate-full",
        )
    )
    assert validation.outcome == "PASSED"
    assert validation.promoted is True
    request = harness.engine.request_artifact_approval(
        RequestArtifactApprovalCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller_model("specification_agent"),
            idempotency_key="request-full",
        )
    )
    assert request.outcome == "PENDING" and request.approval_ref is not None
    harness.gateway.set_decision(
        request.approval_ref,
        ApprovalDecisionData(
            approval_ref=request.approval_ref,
            decision=ApprovalDecisionOutcome.APPROVED,
            content_hash=result.content_hash,
            schema_version=result.schema_version,
            approver_id="reviewer-1",
            decided_at=FIXED_NOW,
            expires_at=FIXED_NOW + timedelta(hours=1),
            policy_version="minimal@v1",
        ),
    )
    applied = harness.engine.apply_approval_decision(
        ApplyApprovalDecisionCommand(
            approval_ref=request.approval_ref,
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=system_caller(),
            idempotency_key="apply-full",
        )
    )
    assert applied.outcome == "APPROVED"

    view = harness.engine.get_artifact(result.artifact_id)
    assert view.versions[0].status == "APPROVED"
    assert view.versions[0].approval_valid is True
    assert view.versions[0].usable is True
    report_view = harness.engine.get_validation_report(validation.report_id)
    assert report_view.outcome == "PASSED"
    assert _count(db_engine, validation_reports) == 1
    assert _count(db_engine, approval_bindings) == 1
    # Query outbox directly.
    with db_engine.connect() as connection:
        event_types = [row[0] for row in connection.execute(select(outbox_events.c.event_type)).all()]
    assert "ArtifactVersionCreated" in event_types
    assert "ValidationCompleted" in event_types
    assert "ArtifactValidated" in event_types
    assert "ArtifactApproved" in event_types
    assert harness.engine.verify_audit_chain() is True

    # Revocation persists history and invalidates usability without erasing status.
    revoked = harness.engine.revoke_approval(
        RevokeApprovalCommand(
            artifact_id=result.artifact_id,
            version_id=result.version_id,
            caller=caller_model("maintainer", kind=ActorKind.HUMAN),
            reason="withdrawn",
            idempotency_key="revoke-full",
        )
    )
    assert revoked.outcome == "REVOKED"
    after = harness.engine.get_version(result.artifact_id, 1)
    assert after.status == "APPROVED"
    assert after.approval_valid is False
    assert after.approval_history_count == 1
    assert after.approval_binding is not None and after.approval_binding.status == "REVOKED"

    # Tampering with audit row is detected by chain verification.
    with db_engine.begin() as connection:
        connection.execute(update(audit_log).where(audit_log.c.sequence == 1).values(outcome="TAMPERED"))
    assert harness.engine.verify_audit_chain() is False


def test_content_store_integrity_and_corruption_failure(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    _create_scope(harness.engine, key="corrupt")
    result = _propose_functional(harness.engine, key="corrupt")
    view = harness.engine.get_artifact(result.artifact_id)
    content_path = tmp_path / "content" / view.versions[0].content_ref
    original = content_path.read_bytes()
    assert harness.content_store.store(result.content_hash, original) == view.versions[0].content_ref
    # Corrupt stored content -> fail closed.
    content_path.write_bytes(b'{"corrupted":true}')
    with pytest.raises(ContentIntegrityError):
        harness.engine.submit_for_validation(
            SubmitForValidationCommand(
                artifact_id=result.artifact_id,
                version_id=result.version_id,
                caller=caller_model("specification_agent"),
                idempotency_key="validate-corrupt",
            )
        )
    assert _count(db_engine, validation_reports) == 0
    assert harness.engine.get_version(result.artifact_id, 1).status == "DRAFT"


class _FailingEventUnitOfWork(SqlAlchemySpecificationUnitOfWork):
    def append_event(self, event: OutboxEvent) -> None:
        raise RuntimeError("simulated outbox failure")


class _FailingEventFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self) -> SqlAlchemySpecificationUnitOfWork:
        return _FailingEventUnitOfWork(self._engine)


def test_transaction_rollback_and_orphan_content_gc(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path, uow_factory=_FailingEventFactory(db_engine))
    _create_scope(harness.engine, key="rollback")
    with pytest.raises(RuntimeError, match="simulated outbox failure"):
        _propose_functional(harness.engine, key="rollback")
    assert _count(db_engine, artifacts) == 0
    refs = harness.content_store.list_refs()
    assert len(refs) == 1
    removed = harness.content_store.gc_orphans(set())
    assert removed == 1
    assert harness.content_store.list_refs() == []


def test_optimistic_concurrency_two_versions_one_wins(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    _create_scope(harness.engine, key="concurrency")
    first = _propose_functional(harness.engine, key="base")
    base_revision = first.artifact_revision
    barrier = threading.Barrier(2)

    contents = [
        functional_content([requirement("REQ-001"), requirement("REQ-002")]),
        functional_content([requirement("REQ-001"), requirement("REQ-003")]),
    ]

    def worker(index: int) -> Any:
        barrier.wait(timeout=10)
        try:
            return _propose_functional(
                harness.engine,
                key=f"concurrent-{index}",
                artifact_id=first.artifact_id,
                expected_version=base_revision,
                content=contents[index],
            )
        except VersionConflictError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(worker, [0, 1]))

    successes = [outcome for outcome in outcomes if not isinstance(outcome, Exception)]
    failures = [outcome for outcome in outcomes if isinstance(outcome, VersionConflictError)]
    assert len(successes) == 1
    assert len(failures) == 1
    view = harness.engine.get_artifact(first.artifact_id)
    assert len(view.versions) == 2
    assert view.revision == base_revision + 1
    # One orphan content blob (loser) can be garbage-collected; referenced ones remain.
    referenced = {version.content_ref for version in view.versions}
    removed = harness.content_store.gc_orphans(referenced)
    assert removed == 1
    assert set(harness.content_store.list_refs()) == referenced


def test_supersession_and_staleness_propagation_are_atomic_in_postgres(db_engine: Engine, tmp_path: Path) -> None:
    harness = _make_harness(db_engine, tmp_path)
    _create_scope(harness.engine, key="stale")

    def approve_human(result: Any, key: str) -> None:
        request = harness.engine.request_artifact_approval(
            RequestArtifactApprovalCommand(
                artifact_id=result.artifact_id,
                version_id=result.version_id,
                caller=caller_model("specification_agent"),
                idempotency_key=f"request-{key}",
            )
        )
        assert request.approval_ref is not None
        harness.gateway.set_decision(
            request.approval_ref,
            ApprovalDecisionData(
                approval_ref=request.approval_ref,
                decision=ApprovalDecisionOutcome.APPROVED,
                content_hash=result.content_hash,
                schema_version=result.schema_version,
                approver_id="reviewer-1",
                decided_at=FIXED_NOW,
                expires_at=FIXED_NOW + timedelta(hours=1),
            ),
        )
        applied = harness.engine.apply_approval_decision(
            ApplyApprovalDecisionCommand(
                approval_ref=request.approval_ref,
                artifact_id=result.artifact_id,
                version_id=result.version_id,
                caller=system_caller(),
                idempotency_key=f"apply-{key}",
            )
        )
        assert applied.outcome == "APPROVED"

    def validate(result: Any, key: str, role: str) -> None:
        validation = harness.engine.submit_for_validation(
            SubmitForValidationCommand(
                artifact_id=result.artifact_id,
                version_id=result.version_id,
                caller=caller_model(role),
                idempotency_key=f"validate-{key}",
            )
        )
        assert validation.promoted is True, validation.findings

    func_v1 = _propose_functional(harness.engine, key="atomic-f1")
    validate(func_v1, "atomic-f1", "specification_agent")
    approve_human(func_v1, "atomic-f1")
    from specflow.specification.domain.value_objects import ArtifactId, ArtifactRef, ContentHash, SchemaVersion

    func_ref = ArtifactRefModel.from_domain(
        ArtifactRef(
            artifact_id=ArtifactId(func_v1.artifact_id),
            version=1,
            content_hash=ContentHash(func_v1.content_hash),
            schema_version=SchemaVersion(1),
        )
    )
    tech = harness.engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=SCOPE_ID,
            artifact_type=ArtifactType.TECHNICAL_SPECIFICATION,
            schema_version=1,
            content=technical_content(),
            caller=caller_model("architecture_agent"),
            idempotency_key="propose-atomic-tech",
            upstream_refs=[func_ref],
        )
    )
    validate(tech, "atomic-tech", "architecture_agent")
    approve_human(tech, "atomic-tech")

    revision = harness.engine.get_artifact(func_v1.artifact_id).revision
    func_v2 = _propose_functional(
        harness.engine,
        key="atomic-f2",
        artifact_id=func_v1.artifact_id,
        expected_version=revision,
        content=functional_content([requirement("REQ-001"), requirement("REQ-002")]),
    )
    validate(func_v2, "atomic-f2", "specification_agent")
    approve_human(func_v2, "atomic-f2")

    assert harness.engine.get_version(func_v1.artifact_id, 1).status == "SUPERSEDED"
    tech_view = harness.engine.get_version(tech.artifact_id, 1)
    assert tech_view.freshness == "STALE"
    assert tech_view.usable is False
    with db_engine.connect() as connection:
        events = [row[0] for row in connection.execute(select(outbox_events.c.event_type)).all()]
    assert {"ArtifactApproved", "ArtifactSuperseded", "ArtifactBecameStale"} <= set(events)

    # Refresh: new technical version against approved functional v2 becomes fresh.
    tech_revision = harness.engine.get_artifact(tech.artifact_id).revision
    func_v2_ref = ArtifactRefModel(
        artifact_id=func_v2.artifact_id,
        version=2,
        content_hash=func_v2.content_hash,
        schema_version=1,
    )
    tech_content_v2 = technical_content()
    tech_content_v2["knownRisks"] = ["Migration risk", "New upstream dependency"]
    tech_v2 = harness.engine.propose_artifact_version(
        ProposeArtifactVersionCommand(
            scope_id=SCOPE_ID,
            artifact_type=ArtifactType.TECHNICAL_SPECIFICATION,
            schema_version=1,
            content=tech_content_v2,
            caller=caller_model("architecture_agent"),
            idempotency_key="propose-atomic-tech-v2-content",
            artifact_id=tech.artifact_id,
            expected_version=tech_revision,
            upstream_refs=[func_v2_ref],
        )
    )
    validate(tech_v2, "atomic-tech-v2", "architecture_agent")
    approve_human(tech_v2, "atomic-tech-v2")
    refreshed = harness.engine.get_version(tech.artifact_id, tech_v2.version_number)
    assert refreshed.status == "APPROVED"
    assert refreshed.freshness == "FRESH"
    assert refreshed.usable is True
    assert tech_v2.version_number == 2
