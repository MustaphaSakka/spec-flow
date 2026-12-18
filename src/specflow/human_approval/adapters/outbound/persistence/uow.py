from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, RowMapping, Transaction, insert, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ....application.contracts import (
    ApprovalOutboxEvent,
    StoredApprovalCommand,
)
from ....domain.model import (
    ApprovalDecision,
    ApprovalHistoryEntry,
    ApprovalRequest,
)
from ....domain.value_objects import (
    ApprovalStatus,
    ArtifactTarget,
    DecisionOutcome,
    GateType,
    PullRequestProposal,
)
from .tables import (
    approval_commands,
    approval_decisions,
    approval_history,
    approval_requests,
    outbox_events,
)


def _require_datetime(value: Any, field_name: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field_name} must be datetime")
    return value


def _require_dict(value: Any, field_name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{field_name} must be an object")
    return dict(value)


class SqlAlchemyHumanApprovalUnitOfWork:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._conn: Connection | None = None
        self._tx: Transaction | None = None

    def begin(self) -> None:
        if self._tx is not None:
            raise RuntimeError("unit of work already begun")
        connection = self._engine.connect()
        self._conn = connection
        self._tx = connection.begin()

    def commit(self) -> None:
        if self._tx is None or self._conn is None:
            raise RuntimeError("unit of work not begun")
        tx, conn = self._tx, self._conn
        try:
            tx.commit()
        except Exception:
            if tx.is_active:
                tx.rollback()
            raise
        finally:
            conn.close()
            self._reset()

    def rollback(self) -> None:
        tx, conn = self._tx, self._conn
        self._reset()
        if tx is not None and tx.is_active:
            try:
                tx.rollback()
            finally:
                if conn is not None:
                    conn.close()
        elif conn is not None:
            conn.close()

    def _reset(self) -> None:
        self._conn = None
        self._tx = None

    @property
    def conn(self) -> Connection:
        if self._conn is None:
            raise RuntimeError("unit of work not begun")
        return self._conn

    # ------------------------------------------------------------- requests

    def insert_request_if_absent(self, request: ApprovalRequest) -> bool:
        target = request.target
        row = self.conn.execute(
            pg_insert(approval_requests)
            .values(
                id=request.id,
                workflow_run_id=request.workflow_run_id,
                workflow_step_id=request.workflow_step_id,
                workflow_step_name=request.workflow_step_name,
                gate_type=request.gate_type.value,
                status=request.status.value,
                scope_id=target.scope_id if target is not None else None,
                artifact_id=target.artifact_id if target is not None else None,
                artifact_type=target.artifact_type if target is not None else None,
                artifact_version=target.version if target is not None else None,
                artifact_version_id=target.version_id if target is not None else None,
                content_hash=target.content_hash if target is not None else None,
                schema_version=target.schema_version if target is not None else None,
                correlation_id=request.correlation_id,
                requested_by=request.requested_by,
                policy_version=request.policy_version,
                idempotency_key=request.idempotency_key,
                request_hash=request.request_hash,
                created_at=request.created_at,
                decided_at=request.decided_at,
                proposal_repository_full_name=(
                    request.proposal.repository_full_name if request.proposal is not None else None
                ),
                proposal_source_branch=(request.proposal.source_branch if request.proposal is not None else None),
                proposal_base_branch=request.proposal.base_branch if request.proposal is not None else None,
                proposal_commit_sha=request.proposal.commit_sha if request.proposal is not None else None,
                proposal_title=request.proposal.title if request.proposal is not None else None,
                proposal_body=request.proposal.body if request.proposal is not None else None,
                proposal=request.proposal.to_payload() if request.proposal is not None else None,
                proposal_hash=request.proposal.content_hash() if request.proposal is not None else None,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(approval_requests.c.id)
        ).first()
        return row is not None

    def find_request_by_idempotency_key(self, idempotency_key: str) -> ApprovalRequest | None:
        row = (
            self.conn.execute(select(approval_requests).where(approval_requests.c.idempotency_key == idempotency_key))
            .mappings()
            .first()
        )
        return self._request_from_row(row) if row is not None else None

    def get_request(self, request_id: UUID, *, for_update: bool = False) -> ApprovalRequest | None:
        statement = select(approval_requests).where(approval_requests.c.id == request_id)
        if for_update:
            statement = statement.with_for_update()
        row = self.conn.execute(statement).mappings().first()
        return self._request_from_row(row) if row is not None else None

    def update_request_status(self, request: ApprovalRequest) -> bool:
        result = self.conn.execute(
            update(approval_requests)
            .where(
                approval_requests.c.id == request.id,
                approval_requests.c.status == ApprovalStatus.PENDING.value,
            )
            .values(status=request.status.value, decided_at=request.decided_at)
        )
        return int(result.rowcount or 0) == 1

    # ------------------------------------------------------------ decisions

    def get_decision(self, request_id: UUID) -> ApprovalDecision | None:
        row = (
            self.conn.execute(select(approval_decisions).where(approval_decisions.c.request_id == request_id))
            .mappings()
            .first()
        )
        return self._decision_from_row(row) if row is not None else None

    def insert_decision(self, decision: ApprovalDecision) -> None:
        self.conn.execute(
            insert(approval_decisions).values(
                id=decision.id,
                request_id=decision.request_id,
                operator_id=decision.operator_id,
                operator_roles=list(decision.operator_roles),
                decision=decision.decision.value,
                comment=decision.comment,
                decided_at=decision.decided_at,
            )
        )

    # --------------------------------------------------------------- history

    def append_history(self, entry: ApprovalHistoryEntry) -> None:
        self.conn.execute(
            insert(approval_history).values(
                id=entry.id,
                request_id=entry.request_id,
                occurred_at=entry.occurred_at,
                actor_id=entry.actor_id,
                actor_kind=entry.actor_kind,
                action=entry.action,
                status_from=entry.status_from.value if entry.status_from is not None else None,
                status_to=entry.status_to.value if entry.status_to is not None else None,
                details=dict(entry.details),
            )
        )

    def list_history(self, request_id: UUID | None = None) -> list[ApprovalHistoryEntry]:
        statement = select(approval_history).order_by(approval_history.c.sequence)
        if request_id is not None:
            statement = statement.where(approval_history.c.request_id == request_id)
        rows = self.conn.execute(statement).mappings().all()
        return [self._history_from_row(row) for row in rows]

    def list_requests_for_workflow(self, workflow_run_id: UUID) -> list[ApprovalRequest]:
        rows = (
            self.conn.execute(
                select(approval_requests)
                .where(approval_requests.c.workflow_run_id == workflow_run_id)
                .order_by(approval_requests.c.created_at, approval_requests.c.id)
            )
            .mappings()
            .all()
        )
        return [self._request_from_row(row) for row in rows]

    def list_pending_requests(self) -> list[ApprovalRequest]:
        rows = (
            self.conn.execute(
                select(approval_requests)
                .where(approval_requests.c.status == ApprovalStatus.PENDING.value)
                .order_by(approval_requests.c.created_at, approval_requests.c.id)
            )
            .mappings()
            .all()
        )
        return [self._request_from_row(row) for row in rows]

    # -------------------------------------------------- commands / outbox

    def get_command(self, idempotency_key: str) -> StoredApprovalCommand | None:
        row = (
            self.conn.execute(select(approval_commands).where(approval_commands.c.idempotency_key == idempotency_key))
            .mappings()
            .first()
        )
        if row is None:
            return None
        return StoredApprovalCommand(
            idempotency_key=str(row["idempotency_key"]),
            command_type=str(row["command_type"]),
            actor_id=str(row["actor_id"]),
            payload_hash=str(row["payload_hash"]),
            result=_require_dict(row["result"], "result"),
            created_at=_require_datetime(row["created_at"], "created_at"),
        )

    def save_command(self, command: StoredApprovalCommand) -> None:
        self.conn.execute(
            insert(approval_commands).values(
                idempotency_key=command.idempotency_key,
                command_type=command.command_type,
                actor_id=command.actor_id,
                payload_hash=command.payload_hash,
                result=command.result,
                created_at=command.created_at,
            )
        )

    def append_event(self, event: ApprovalOutboxEvent) -> None:
        self.conn.execute(
            insert(outbox_events).values(
                id=event.id,
                aggregate_type=event.aggregate_type,
                aggregate_id=event.aggregate_id,
                event_type=event.event_type,
                schema_version=event.schema_version,
                payload=event.payload,
                occurred_at=event.occurred_at,
                published_at=None,
                attempts=0,
            )
        )

    # --------------------------------------------------------------- mapping

    @staticmethod
    def _request_from_row(row: RowMapping) -> ApprovalRequest:
        target: ArtifactTarget | None = None
        if row["artifact_id"] is not None:
            target = ArtifactTarget(
                scope_id=UUID(str(row["scope_id"])),
                artifact_id=UUID(str(row["artifact_id"])),
                artifact_type=str(row["artifact_type"]),
                version=int(row["artifact_version"]),
                version_id=UUID(str(row["artifact_version_id"])),
                content_hash=str(row["content_hash"]),
                schema_version=int(row["schema_version"]),
            )
        proposal_raw = row["proposal"]
        proposal = PullRequestProposal.from_payload(dict(proposal_raw)) if isinstance(proposal_raw, dict) else None
        return ApprovalRequest(
            id=UUID(str(row["id"])),
            workflow_run_id=UUID(str(row["workflow_run_id"])),
            workflow_step_id=UUID(str(row["workflow_step_id"])) if row["workflow_step_id"] is not None else None,
            workflow_step_name=str(row["workflow_step_name"]),
            gate_type=GateType(str(row["gate_type"])),
            status=ApprovalStatus(str(row["status"])),
            target=target,
            requested_by=str(row["requested_by"]),
            policy_version=str(row["policy_version"]),
            idempotency_key=str(row["idempotency_key"]),
            correlation_id=str(row["correlation_id"]),
            created_at=_require_datetime(row["created_at"], "created_at"),
            decided_at=(_require_datetime(row["decided_at"], "decided_at") if row["decided_at"] is not None else None),
            request_hash=str(row["request_hash"]),
            proposal=proposal,
        )

    @staticmethod
    def _decision_from_row(row: RowMapping) -> ApprovalDecision:
        roles_raw = row["operator_roles"]
        roles: Sequence[Any] = roles_raw if isinstance(roles_raw, list) else []
        return ApprovalDecision(
            id=UUID(str(row["id"])),
            request_id=UUID(str(row["request_id"])),
            operator_id=str(row["operator_id"]),
            operator_roles=tuple(str(item) for item in roles),
            decision=DecisionOutcome(str(row["decision"])),
            comment=str(row["comment"]) if row["comment"] is not None else None,
            decided_at=_require_datetime(row["decided_at"], "decided_at"),
        )

    @staticmethod
    def _history_from_row(row: RowMapping) -> ApprovalHistoryEntry:
        return ApprovalHistoryEntry(
            sequence=int(row["sequence"]),
            id=UUID(str(row["id"])),
            request_id=UUID(str(row["request_id"])),
            occurred_at=_require_datetime(row["occurred_at"], "occurred_at"),
            actor_id=str(row["actor_id"]),
            actor_kind=str(row["actor_kind"]),
            action=str(row["action"]),
            status_from=ApprovalStatus(str(row["status_from"])) if row["status_from"] is not None else None,
            status_to=ApprovalStatus(str(row["status_to"])) if row["status_to"] is not None else None,
            details=_require_dict(row["details"], "details"),
        )


class SqlAlchemyHumanApprovalUnitOfWorkFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self) -> SqlAlchemyHumanApprovalUnitOfWork:
        return SqlAlchemyHumanApprovalUnitOfWork(self._engine)
