from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, Transaction, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError

from ...application.contracts import (
    CachedArtifactScope,
    StoredCommand,
    WorkflowOutboxEvent,
    WorkflowTransitionRecord,
)
from ...application.errors import WorkflowConflictError
from ...application.ports import InboxParticipant
from ...domain.model import StepAttempt, WorkflowRun, WorkflowStep
from ...domain.value_objects import (
    CycleNumber,
    StepAttemptId,
    StepName,
    StepState,
    WorkflowLimits,
    WorkflowRunId,
    WorkflowState,
    WorkflowStepId,
)
from .tables import (
    artifact_scope_index,
    outbox_events,
    step_attempts,
    workflow_commands,
    workflow_runs,
    workflow_steps,
    workflow_transitions,
)

InboxFactory = Callable[[Connection], InboxParticipant]


def _require_datetime(value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError("expected datetime")
    return value


def _optional_datetime(value: Any) -> datetime | None:
    return _require_datetime(value) if value is not None else None


class SqlAlchemyWorkflowUnitOfWork:
    def __init__(self, engine: Engine, inbox_factory: InboxFactory) -> None:
        self._engine = engine
        self._inbox_factory = inbox_factory
        self._conn: Connection | None = None
        self._tx: Transaction | None = None
        self._inbox: InboxParticipant | None = None

    def begin(self) -> None:
        if self._tx is not None:
            raise RuntimeError("workflow unit of work already begun")
        connection = self._engine.connect()
        self._conn = connection
        self._tx = connection.begin()
        self._inbox = self._inbox_factory(connection)

    def commit(self) -> None:
        if self._tx is None or self._conn is None:
            raise RuntimeError("workflow unit of work not begun")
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
        self._inbox = None

    def _connection(self) -> Connection:
        if self._conn is None:
            raise RuntimeError("workflow unit of work not begun")
        return self._conn

    @property
    def inbox(self) -> InboxParticipant:
        if self._inbox is None:
            raise RuntimeError("workflow unit of work not begun")
        return self._inbox

    # Queries --------------------------------------------------------------

    def get_workflow(self, workflow_id: UUID, *, for_update: bool = False) -> WorkflowRun | None:
        statement = select(workflow_runs).where(workflow_runs.c.id == workflow_id)
        if for_update:
            statement = statement.with_for_update()
        row = self._connection().execute(statement).mappings().first()
        if row is None:
            return None
        return self._load_workflow(row)

    def find_active_workflow_by_issue(self, repository_id: int, issue_number: int) -> WorkflowRun | None:
        row = (
            self._connection()
            .execute(
                select(workflow_runs.c.id)
                .where(
                    workflow_runs.c.repository_id == repository_id,
                    workflow_runs.c.issue_number == issue_number,
                    workflow_runs.c.state.notin_(("COMPLETED", "FAILED", "CANCELLED")),
                )
                .order_by(workflow_runs.c.created_at.desc())
                .limit(1)
            )
            .first()
        )
        if row is None:
            return None
        return self.get_workflow(UUID(str(row[0])))

    def find_latest_workflow_by_issue(self, repository_id: int, issue_number: int) -> WorkflowRun | None:
        row = (
            self._connection()
            .execute(
                select(workflow_runs.c.id)
                .where(
                    workflow_runs.c.repository_id == repository_id,
                    workflow_runs.c.issue_number == issue_number,
                )
                .order_by(workflow_runs.c.created_at.desc(), workflow_runs.c.id.desc())
                .limit(1)
            )
            .first()
        )
        return self.get_workflow(UUID(str(row[0]))) if row is not None else None

    def find_active_workflow_by_scope(self, scope_id: UUID) -> WorkflowRun | None:
        row = (
            self._connection()
            .execute(
                select(workflow_runs.c.id)
                .where(
                    workflow_runs.c.scope_id == scope_id,
                    workflow_runs.c.state.notin_(("COMPLETED", "FAILED", "CANCELLED")),
                )
                .order_by(workflow_runs.c.created_at.desc())
                .limit(1)
            )
            .first()
        )
        if row is None:
            return None
        return self.get_workflow(UUID(str(row[0])))

    def find_workflow_by_request_event(self, event_id: UUID) -> WorkflowRun | None:
        row = (
            self._connection()
            .execute(select(workflow_runs.c.id).where(workflow_runs.c.request_event_id == event_id))
            .first()
        )
        return self.get_workflow(UUID(str(row[0]))) if row is not None else None

    def find_workflow_by_idempotency_key(self, key: str) -> WorkflowRun | None:
        row = (
            self._connection()
            .execute(select(workflow_runs.c.id).where(workflow_runs.c.request_idempotency_key == key))
            .first()
        )
        return self.get_workflow(UUID(str(row[0]))) if row is not None else None

    def _load_workflow(self, row: RowMapping) -> WorkflowRun:
        connection = self._connection()
        run_id = UUID(str(row["id"]))
        step_rows = (
            connection.execute(
                select(workflow_steps)
                .where(workflow_steps.c.workflow_run_id == run_id)
                .order_by(workflow_steps.c.created_at, workflow_steps.c.id)
            )
            .mappings()
            .all()
        )
        steps: list[WorkflowStep] = []
        for step_row in step_rows:
            attempt_rows = (
                connection.execute(
                    select(step_attempts)
                    .where(step_attempts.c.step_id == step_row["id"])
                    .order_by(step_attempts.c.attempt_number)
                )
                .mappings()
                .all()
            )
            attempts = [self._attempt_from_row(attempt_row) for attempt_row in attempt_rows]
            steps.append(self._step_from_row(step_row, attempts))
        limits_raw = row["limits"]
        limits = WorkflowLimits(
            max_attempts_per_step=int(limits_raw.get("max_attempts_per_step", 3)),
            max_steps=limits_raw.get("max_steps"),
            max_duration_seconds=limits_raw.get("max_duration_seconds"),
        )
        previous_raw = row["previous_workflow_run_id"]
        intake_raw = row["source_intake_id"]
        return WorkflowRun(
            id=WorkflowRunId(run_id),
            repository_id=int(row["repository_id"]),
            issue_number=int(row["issue_number"]),
            source_intake_id=UUID(str(intake_raw)) if intake_raw is not None else None,
            source_delivery_id=str(row["source_delivery_id"]) if row["source_delivery_id"] is not None else None,
            request_event_id=UUID(str(row["request_event_id"])),
            request_idempotency_key=str(row["request_idempotency_key"]),
            scope_id=UUID(str(row["scope_id"])),
            state=WorkflowState(str(row["state"])),
            cycle=CycleNumber(int(row["cycle"])),
            previous_workflow_run_id=WorkflowRunId(UUID(str(previous_raw))) if previous_raw is not None else None,
            revision=int(row["revision"]),
            correlation_id=str(row["correlation_id"]),
            policy_version=str(row["policy_version"]) if row["policy_version"] is not None else None,
            risk_level=str(row["risk_level"]) if row["risk_level"] is not None else None,
            iteration_counts=dict(row["iteration_counts"]) if isinstance(row["iteration_counts"], dict) else {},
            feedback=dict(row["feedback"]) if isinstance(row["feedback"], dict) else None,
            issue_context=dict(row["issue_context"]) if isinstance(row.get("issue_context"), dict) else None,
            limits=limits,
            terminal_reason=str(row["terminal_reason"]) if row["terminal_reason"] is not None else None,
            escalation_reason=str(row["escalation_reason"]) if row["escalation_reason"] is not None else None,
            suspended_at=_optional_datetime(row["suspended_at"]),
            terminal_at=_optional_datetime(row["terminal_at"]),
            created_at=_require_datetime(row["created_at"]),
            updated_at=_require_datetime(row["updated_at"]),
            steps=steps,
        )

    @staticmethod
    def _step_from_row(row: RowMapping, attempts: list[StepAttempt]) -> WorkflowStep:
        return WorkflowStep(
            id=WorkflowStepId(UUID(str(row["id"]))),
            workflow_run_id=WorkflowRunId(UUID(str(row["workflow_run_id"]))),
            step_name=StepName(str(row["step_name"])),
            state=StepState(str(row["state"])),
            attempt=int(row["attempt"]),
            max_attempts=int(row["max_attempts"]),
            created_at=_require_datetime(row["created_at"]),
            updated_at=_require_datetime(row["updated_at"]),
            lease_owner=str(row["lease_owner"]) if row["lease_owner"] is not None else None,
            lease_epoch=int(row["lease_epoch"]),
            lease_expires_at=_optional_datetime(row["lease_expires_at"]),
            next_attempt_at=_optional_datetime(row["next_attempt_at"]),
            last_error_code=str(row["last_error_code"]) if row["last_error_code"] is not None else None,
            started_at=_optional_datetime(row["started_at"]),
            finished_at=_optional_datetime(row["finished_at"]),
            attempts=attempts,
        )

    @staticmethod
    def _attempt_from_row(row: RowMapping) -> StepAttempt:
        return StepAttempt(
            id=StepAttemptId(UUID(str(row["id"]))),
            attempt_number=int(row["attempt_number"]),
            status=StepState(str(row["status"])),
            created_at=_require_datetime(row["created_at"]),
            updated_at=_require_datetime(row["updated_at"]),
            lease_owner=str(row["lease_owner"]) if row["lease_owner"] is not None else None,
            lease_epoch=int(row["lease_epoch"]),
            lease_expires_at=_optional_datetime(row["lease_expires_at"]),
            next_attempt_at=_optional_datetime(row["next_attempt_at"]),
            started_at=_optional_datetime(row["started_at"]),
            finished_at=_optional_datetime(row["finished_at"]),
            last_error_code=str(row["last_error_code"]) if row["last_error_code"] is not None else None,
        )

    def find_step_run_id(self, step_id: UUID) -> UUID | None:
        row = (
            self._connection()
            .execute(select(workflow_steps.c.workflow_run_id).where(workflow_steps.c.id == step_id))
            .first()
        )
        return UUID(str(row[0])) if row is not None else None

    def find_claimable_step(self, now: datetime) -> tuple[UUID, UUID] | None:
        row = (
            self._connection()
            .execute(
                select(workflow_steps.c.workflow_run_id, workflow_steps.c.id)
                .where(
                    workflow_steps.c.state == StepState.PENDING.value,
                    or_(workflow_steps.c.next_attempt_at.is_(None), workflow_steps.c.next_attempt_at <= now),
                )
                .order_by(workflow_steps.c.created_at, workflow_steps.c.id)
                .limit(1)
            )
            .first()
        )
        if row is None:
            return None
        return UUID(str(row[0])), UUID(str(row[1]))

    def lock_step(self, step_id: UUID, *, skip_locked: bool = False) -> bool:
        row = (
            self._connection()
            .execute(
                select(workflow_steps.c.id)
                .where(workflow_steps.c.id == step_id)
                .with_for_update(skip_locked=skip_locked)
            )
            .first()
        )
        return row is not None

    def find_expired_step(self, now: datetime) -> tuple[UUID, UUID] | None:
        row = (
            self._connection()
            .execute(
                select(workflow_steps.c.workflow_run_id, workflow_steps.c.id)
                .where(
                    workflow_steps.c.state == StepState.LEASED.value,
                    workflow_steps.c.lease_expires_at.is_not(None),
                    workflow_steps.c.lease_expires_at < now,
                )
                .order_by(workflow_steps.c.lease_expires_at, workflow_steps.c.id)
                .limit(1)
            )
            .first()
        )
        if row is None:
            return None
        return UUID(str(row[0])), UUID(str(row[1]))

    def confirm_step_fence(self, step_id: UUID, lease_owner: str, lease_epoch: int) -> bool:
        connection = self._connection()
        step_row = connection.execute(
            select(workflow_steps.c.id)
            .where(workflow_steps.c.id == step_id, workflow_steps.c.lease_epoch == lease_epoch)
            .with_for_update()
        ).first()
        if step_row is None:
            return False
        attempt_row = connection.execute(
            select(step_attempts.c.id).where(
                step_attempts.c.step_id == step_id,
                step_attempts.c.lease_owner == lease_owner,
                step_attempts.c.lease_epoch == lease_epoch,
            )
        ).first()
        return attempt_row is not None

    def list_active_workflows(self) -> list[WorkflowRun]:
        ids = (
            self._connection()
            .execute(
                select(workflow_runs.c.id)
                .where(workflow_runs.c.state.notin_(("COMPLETED", "FAILED", "CANCELLED")))
                .order_by(workflow_runs.c.created_at)
            )
            .scalars()
            .all()
        )
        result: list[WorkflowRun] = []
        for raw_id in ids:
            run = self.get_workflow(UUID(str(raw_id)))
            if run is not None:
                result.append(run)
        return result

    # Commands -------------------------------------------------------------

    def save_workflow(self, run: WorkflowRun, *, created: bool) -> None:
        connection = self._connection()
        values = {
            "repository_id": run.repository_id,
            "issue_number": run.issue_number,
            "source_intake_id": run.source_intake_id,
            "source_delivery_id": run.source_delivery_id,
            "request_event_id": run.request_event_id,
            "request_idempotency_key": run.request_idempotency_key,
            "scope_id": run.scope_id,
            "state": run.state.value,
            "cycle": run.cycle.value,
            "previous_workflow_run_id": run.previous_workflow_run_id.value
            if run.previous_workflow_run_id is not None
            else None,
            "revision": run.revision,
            "correlation_id": run.correlation_id,
            "policy_version": run.policy_version,
            "risk_level": run.risk_level,
            "iteration_counts": dict(run.iteration_counts),
            "feedback": run.feedback,
            "issue_context": run.issue_context,
            "limits": {
                "max_attempts_per_step": run.limits.max_attempts_per_step,
                "max_steps": run.limits.max_steps,
                "max_duration_seconds": run.limits.max_duration_seconds,
            },
            "terminal_reason": run.terminal_reason,
            "escalation_reason": run.escalation_reason,
            "suspended_at": run.suspended_at,
            "terminal_at": run.terminal_at,
            "updated_at": run.updated_at,
        }
        if created:
            statement = (
                pg_insert(workflow_runs)
                .values(id=run.id.value, created_at=run.created_at, **values)
                .on_conflict_do_nothing()
                .returning(workflow_runs.c.id)
            )
            inserted = connection.execute(statement).first()
            if inserted is None:
                raise WorkflowConflictError("workflow request conflicts with an existing workflow")
        else:
            result = connection.execute(
                update(workflow_runs).where(workflow_runs.c.id == run.id.value).values(**values)
            )
            if result.rowcount != 1:
                raise WorkflowConflictError("workflow was not found for update")
        try:
            for step in run.steps:
                self._save_step(step)
        except IntegrityError as exc:
            raise WorkflowConflictError("workflow step conflict or active-step uniqueness violated") from exc

    def _save_step(self, step: WorkflowStep) -> None:
        connection = self._connection()
        step_values = {
            "workflow_run_id": step.workflow_run_id.value,
            "step_name": step.step_name.value,
            "state": step.state.value,
            "attempt": step.attempt,
            "max_attempts": step.max_attempts,
            "idempotency_key": step.idempotency_key,
            "lease_owner": step.lease_owner,
            "lease_epoch": step.lease_epoch,
            "lease_expires_at": step.lease_expires_at,
            "next_attempt_at": step.next_attempt_at,
            "last_error_code": step.last_error_code,
            "started_at": step.started_at,
            "finished_at": step.finished_at,
            "created_at": step.created_at,
            "updated_at": step.updated_at,
        }
        existing = connection.execute(select(workflow_steps.c.id).where(workflow_steps.c.id == step.id.value)).first()
        if existing is None:
            connection.execute(pg_insert(workflow_steps).values(id=step.id.value, **step_values))
        else:
            connection.execute(update(workflow_steps).where(workflow_steps.c.id == step.id.value).values(**step_values))
        # Les tentatives sont append-only : mise à jour/insertion ciblée (pas de suppression d'historique).
        for attempt in step.attempts:
            attempt_values = {
                "step_id": step.id.value,
                "attempt_number": attempt.attempt_number,
                "status": attempt.status.value,
                "lease_owner": attempt.lease_owner,
                "lease_epoch": attempt.lease_epoch,
                "lease_expires_at": attempt.lease_expires_at,
                "next_attempt_at": attempt.next_attempt_at,
                "started_at": attempt.started_at,
                "finished_at": attempt.finished_at,
                "last_error_code": attempt.last_error_code,
                "created_at": attempt.created_at,
                "updated_at": attempt.updated_at,
            }
            existing_attempt = connection.execute(
                select(step_attempts.c.id).where(
                    step_attempts.c.step_id == step.id.value,
                    step_attempts.c.attempt_number == attempt.attempt_number,
                )
            ).first()
            if existing_attempt is None:
                connection.execute(pg_insert(step_attempts).values(id=attempt.id.value, **attempt_values))
            else:
                connection.execute(
                    update(step_attempts)
                    .where(
                        step_attempts.c.step_id == step.id.value,
                        step_attempts.c.attempt_number == attempt.attempt_number,
                    )
                    .values(**attempt_values)
                )

    def append_transition(self, record: WorkflowTransitionRecord) -> None:
        self._connection().execute(
            pg_insert(workflow_transitions).values(
                workflow_run_id=record.workflow_run_id,
                occurred_at=record.occurred_at,
                trigger=record.trigger,
                from_state=record.from_state,
                to_state=record.to_state,
                actor_id=record.actor_id,
                correlation_id=record.correlation_id,
                reason_code=record.reason_code,
                details=record.details,
            )
        )

    def append_outbox_event(self, event: WorkflowOutboxEvent) -> None:
        self._connection().execute(
            pg_insert(outbox_events).values(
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

    def get_command(self, idempotency_key: str) -> StoredCommand | None:
        row = (
            self._connection()
            .execute(select(workflow_commands).where(workflow_commands.c.idempotency_key == idempotency_key))
            .mappings()
            .first()
        )
        if row is None:
            return None
        return StoredCommand(
            idempotency_key=str(row["idempotency_key"]),
            command_type=str(row["command_type"]),
            actor_id=str(row["actor_id"]),
            payload_hash=str(row["payload_hash"]),
            result=dict(row["result"]) if isinstance(row["result"], dict) else {},
            created_at=_require_datetime(row["created_at"]),
        )

    def save_command(self, command: StoredCommand) -> None:
        self._connection().execute(
            pg_insert(workflow_commands).values(
                idempotency_key=command.idempotency_key,
                command_type=command.command_type,
                actor_id=command.actor_id,
                payload_hash=command.payload_hash,
                result=command.result,
                created_at=command.created_at,
            )
        )

    def get_cached_artifact_scope(self, artifact_id: UUID) -> CachedArtifactScope | None:
        row = (
            self._connection()
            .execute(select(artifact_scope_index).where(artifact_scope_index.c.artifact_id == artifact_id))
            .mappings()
            .first()
        )
        if row is None:
            return None
        return CachedArtifactScope(
            artifact_id=UUID(str(row["artifact_id"])),
            scope_id=UUID(str(row["scope_id"])),
            artifact_type=str(row["artifact_type"]),
            resolved_at=_require_datetime(row["resolved_at"]),
        )

    def save_cached_artifact_scope(self, entry: CachedArtifactScope) -> None:
        self._connection().execute(
            pg_insert(artifact_scope_index)
            .values(
                artifact_id=entry.artifact_id,
                scope_id=entry.scope_id,
                artifact_type=entry.artifact_type,
                resolved_at=entry.resolved_at,
            )
            .on_conflict_do_nothing(index_elements=["artifact_id"])
        )


class SqlAlchemyWorkflowUnitOfWorkFactory:
    def __init__(self, engine: Engine, inbox_factory: InboxFactory) -> None:
        self._engine = engine
        self._inbox_factory = inbox_factory

    def create(self) -> SqlAlchemyWorkflowUnitOfWork:
        return SqlAlchemyWorkflowUnitOfWork(self._engine, self._inbox_factory)


def command_payload_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return "sha256:" + sha256(encoded).hexdigest()
