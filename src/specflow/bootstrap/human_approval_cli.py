from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine

from ..event_delivery.adapters.observability import JsonDeliveryLogger
from ..human_approval.adapters.inbound.cli import (
    dispatch,
    parse_args,
    serialize_payload,
)
from ..human_approval.adapters.outbound.identity.local_config import LocalIdentityProvider
from ..human_approval.domain.errors import HumanApprovalError
from ..shared.clock import SystemClock
from ..shared.ids import Uuid4Generator
from ..specification.adapters.outbound.approvals.fake_gateway import InMemoryApprovalGateway
from ..specification.adapters.outbound.content.filesystem_store import FileSystemContentStore
from ..specification.adapters.outbound.persistence.uow import SqlAlchemySpecificationUnitOfWorkFactory
from ..specification.adapters.outbound.schemas.jsonschema_validator import JsonSchema202012Validator
from ..specification.application.engine import SpecificationEngine
from .human_approval import (
    SpecificationArtifactStatusAdapter,
    build_human_approval_service,
)


def _error(message: str, *, code: str = "cli_error") -> int:
    print(json.dumps({"error": {"code": code, "message": message}}, ensure_ascii=False), file=sys.stderr)
    return 1


def _resolve_required(
    cli_value: str | None,
    environ: Mapping[str, str],
    env_key: str,
    name: str,
) -> str | None:
    value = cli_value if cli_value is not None else environ.get(env_key)
    if value is None or not value.strip():
        return None
    return value.strip()


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    args = parse_args(argv)
    env = os.environ if environ is None else environ
    database_url = _resolve_required(args.database_url, env, "DATABASE_URL", "database URL")
    operators_file = _resolve_required(args.operators_file, env, "SPECFLOW_OPERATORS_FILE", "operators file")
    operator_id = _resolve_required(args.operator_id, env, "SPECFLOW_OPERATOR_ID", "operator id")
    missing: list[str] = []
    if database_url is None:
        missing.append("--database-url or DATABASE_URL")
    if operators_file is None:
        missing.append("--operators-file or SPECFLOW_OPERATORS_FILE")
    if operator_id is None:
        missing.append("--operator-id or SPECFLOW_OPERATOR_ID")
    if missing:
        return _error(f"missing configuration: {', '.join(missing)}", code="missing_configuration")
    assert database_url is not None and operators_file is not None and operator_id is not None
    content_store = args.content_store_path or env.get("SPECFLOW_CONTENT_STORE_PATH") or ".specflow-content"
    try:
        identity_provider = LocalIdentityProvider.from_file(Path(operators_file))
    except HumanApprovalError as exc:
        return _error(str(exc), code="identity_configuration_error")
    engine = create_engine(database_url, pool_pre_ping=True)
    try:
        artifact_status_port = SpecificationArtifactStatusAdapter()
        service = build_human_approval_service(
            engine=engine,
            identity_provider=identity_provider,
            artifact_status_port=artifact_status_port,
            clock=SystemClock(),
            id_generator=Uuid4Generator(),
            logger=JsonDeliveryLogger("specflow.human_approval"),
        )
        specification_engine = SpecificationEngine(
            uow_factory=SqlAlchemySpecificationUnitOfWorkFactory(engine),
            content_store=FileSystemContentStore(Path(content_store)),
            schema_validator=JsonSchema202012Validator(),
            approval_gateway=InMemoryApprovalGateway(),
            semantic_analysis=None,
            clock=SystemClock(),
            id_generator=Uuid4Generator(),
        )
        artifact_status_port.bind(specification_engine)
        payload: Any = dispatch(service, operator_id, args)
    except HumanApprovalError as exc:
        return _error(str(exc), code=type(exc).__name__)
    except Exception as exc:
        return _error(type(exc).__name__, code="cli_failure")
    finally:
        engine.dispose()
    print(serialize_payload(payload))
    return 0


if __name__ == "__main__":  # pragma: no cover - entrypoint CLI
    raise SystemExit(main())
