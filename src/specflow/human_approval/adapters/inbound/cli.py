from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from typing import Any
from uuid import UUID

from ...application.contracts import (
    DecideApprovalCommand,
    DecideApprovalResult,
)
from ...application.service import HumanApprovalService
from ...domain.value_objects import DecisionOutcome


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="specflow-approvals",
        description="CLI opérateur minimale pour les approbations humaines persistées SpecFlow (MVP-2).",
    )
    parser.add_argument("--database-url", default=None, help="URL PostgreSQL (ou variable DATABASE_URL)")
    parser.add_argument(
        "--operators-file",
        default=None,
        help="Fichier JSON d'identités locales (ou variable SPECFLOW_OPERATORS_FILE)",
    )
    parser.add_argument(
        "--operator-id",
        default=None,
        help="Identité d'opérateur configurée (ou variable SPECFLOW_OPERATOR_ID)",
    )
    parser.add_argument(
        "--content-store-path",
        default=None,
        help="Répertoire de contenu M2 pour afficher l'état des artefacts (ou SPECFLOW_CONTENT_STORE_PATH)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("pending", help="Lister les demandes d'approbation en attente")
    show = subparsers.add_parser("show", help="Consulter le détail d'une demande")
    show.add_argument("request_id", type=UUID)
    artifact = subparsers.add_parser("artifact", help="Consulter l'artefact associé à une demande")
    artifact.add_argument("request_id", type=UUID)
    approve = subparsers.add_parser("approve", help="Approuver une demande")
    approve.add_argument("request_id", type=UUID)
    approve.add_argument("--comment", default=None)
    approve.add_argument("--idempotency-key", default=None)
    reject = subparsers.add_parser("reject", help="Rejeter une demande avec motif/commentaire éventuel")
    reject.add_argument("request_id", type=UUID)
    reject.add_argument("--comment", default=None)
    reject.add_argument("--idempotency-key", default=None)
    history = subparsers.add_parser("history", help="Consulter l'historique des décisions et événements")
    history.add_argument("--request-id", type=UUID, default=None)
    return parser


def _decision(
    service: HumanApprovalService,
    *,
    operator_id: str,
    request_id: UUID,
    decision: DecisionOutcome,
    comment: str | None,
    idempotency_key: str | None,
) -> DecideApprovalResult:
    key = idempotency_key or f"cli:{decision.value.lower()}:{request_id}:{operator_id}"
    return service.decide(
        DecideApprovalCommand(
            request_id=request_id,
            operator_id=operator_id,
            decision=decision,
            comment=comment,
            idempotency_key=key,
        )
    )


def dispatch(service: HumanApprovalService, operator_id: str, args: argparse.Namespace) -> Any:
    command = args.command
    if command == "pending":
        return service.list_pending_requests(operator_id)
    if command == "show":
        return service.get_request(operator_id, args.request_id)
    if command == "artifact":
        return service.get_artifact_association(operator_id, args.request_id)
    if command == "approve":
        return _decision(
            service,
            operator_id=operator_id,
            request_id=args.request_id,
            decision=DecisionOutcome.APPROVED,
            comment=args.comment,
            idempotency_key=args.idempotency_key,
        )
    if command == "reject":
        return _decision(
            service,
            operator_id=operator_id,
            request_id=args.request_id,
            decision=DecisionOutcome.REJECTED,
            comment=args.comment,
            idempotency_key=args.idempotency_key,
        )
    if command == "history":
        return service.list_history(operator_id, request_id=args.request_id)
    raise ValueError(f"unknown command {command!r}")


def serialize_payload(payload: Any) -> str:
    if isinstance(payload, list):
        data = [item.model_dump(mode="json") for item in payload]
    else:
        data = payload.model_dump(mode="json")
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)


def parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    return build_parser().parse_args(argv)
