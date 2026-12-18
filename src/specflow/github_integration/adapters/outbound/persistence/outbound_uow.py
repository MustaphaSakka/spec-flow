from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, RowMapping, Transaction, insert, select, update

from ....domain.outbound import PullRequestEventRecord, PullRequestRecord
from .tables import pull_request_events, pull_requests


def _require_datetime(value: Any, field: str) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{field} must be datetime")
    return value


def _optional_datetime(value: Any, field: str) -> datetime | None:
    if value is None:
        return None
    return _require_datetime(value, field)


class _SqlAlchemyPullRequestStore:
    def __init__(self, connection: Connection) -> None:
        self._conn = connection

    @staticmethod
    def _record_from_row(row: RowMapping) -> PullRequestRecord:
        return PullRequestRecord(
            id=UUID(str(row["id"])),
            workflow_run_id=UUID(str(row["workflow_run_id"])),
            workflow_step_id=(UUID(str(row["workflow_step_id"])) if row["workflow_step_id"] is not None else None),
            repository_id=int(row["repository_id"]),
            repository_full_name=str(row["repository_full_name"]),
            installation_id=int(row["installation_id"]),
            source_branch=str(row["source_branch"]),
            base_branch=str(row["base_branch"]),
            commit_sha=str(row["commit_sha"]),
            title=str(row["title"]),
            body_hash=str(row["body_hash"]),
            proposal_hash=str(row["proposal_hash"]),
            state=str(row["state"]),  # type: ignore[arg-type]
            idempotency_key=str(row["idempotency_key"]),
            github_pr_id=int(row["github_pr_id"]) if row["github_pr_id"] is not None else None,
            github_pr_number=int(row["github_pr_number"]) if row["github_pr_number"] is not None else None,
            github_url=str(row["github_url"]) if row["github_url"] is not None else None,
            created_at=_require_datetime(row["created_at"], "created_at"),
            updated_at=_require_datetime(row["updated_at"], "updated_at"),
            reconciled_at=_optional_datetime(row["reconciled_at"], "reconciled_at"),
            attempts=int(row["attempts"]),
            last_error_code=str(row["last_error_code"]) if row["last_error_code"] is not None else None,
        )

    def get_by_idempotency_key(self, idempotency_key: str) -> PullRequestRecord | None:
        row = (
            self._conn.execute(select(pull_requests).where(pull_requests.c.idempotency_key == idempotency_key))
            .mappings()
            .first()
        )
        return self._record_from_row(row) if row is not None else None

    def get_by_natural_key(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        commit_sha: str,
    ) -> PullRequestRecord | None:
        row = (
            self._conn.execute(
                select(pull_requests).where(
                    pull_requests.c.repository_full_name == repository_full_name,
                    pull_requests.c.source_branch == source_branch,
                    pull_requests.c.base_branch == base_branch,
                    pull_requests.c.commit_sha == commit_sha,
                )
            )
            .mappings()
            .first()
        )
        return self._record_from_row(row) if row is not None else None

    def get_by_github_number(self, repository_full_name: str, number: int) -> PullRequestRecord | None:
        row = (
            self._conn.execute(
                select(pull_requests).where(
                    pull_requests.c.repository_full_name == repository_full_name,
                    pull_requests.c.github_pr_number == number,
                )
            )
            .mappings()
            .first()
        )
        return self._record_from_row(row) if row is not None else None

    def insert(self, record: PullRequestRecord) -> None:
        self._conn.execute(
            insert(pull_requests).values(
                id=record.id,
                workflow_run_id=record.workflow_run_id,
                workflow_step_id=record.workflow_step_id,
                repository_id=record.repository_id,
                repository_full_name=record.repository_full_name,
                installation_id=record.installation_id,
                source_branch=record.source_branch,
                base_branch=record.base_branch,
                commit_sha=record.commit_sha,
                title=record.title,
                body_hash=record.body_hash,
                proposal_hash=record.proposal_hash,
                state=record.state,
                idempotency_key=record.idempotency_key,
                github_pr_id=record.github_pr_id,
                github_pr_number=record.github_pr_number,
                github_url=record.github_url,
                attempts=record.attempts,
                last_error_code=record.last_error_code,
                created_at=record.created_at,
                updated_at=record.updated_at,
                reconciled_at=record.reconciled_at,
            )
        )

    def update(self, record: PullRequestRecord) -> None:
        result = self._conn.execute(
            update(pull_requests)
            .where(pull_requests.c.id == record.id)
            .values(
                state=record.state,
                github_pr_id=record.github_pr_id,
                github_pr_number=record.github_pr_number,
                github_url=record.github_url,
                updated_at=record.updated_at,
                reconciled_at=record.reconciled_at,
                attempts=record.attempts,
                last_error_code=record.last_error_code,
            )
        )
        if int(result.rowcount or 0) != 1:
            raise RuntimeError("pull request record not found for update")

    def append_event(self, event: PullRequestEventRecord) -> None:
        self._conn.execute(
            insert(pull_request_events).values(
                id=event.id,
                workflow_run_id=event.workflow_run_id,
                pull_request_id=event.pull_request_id,
                event_type=event.event_type,
                details=dict(event.details),
                occurred_at=event.occurred_at,
            )
        )


class SqlAlchemyPullRequestStoreUnitOfWork:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._conn: Connection | None = None
        self._tx: Transaction | None = None
        self._store: _SqlAlchemyPullRequestStore | None = None

    def begin(self) -> None:
        if self._tx is not None:
            raise RuntimeError("unit of work already begun")
        connection = self._engine.connect()
        self._conn = connection
        self._tx = connection.begin()
        self._store = _SqlAlchemyPullRequestStore(connection)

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
            self._conn = None
            self._tx = None
            self._store = None

    def rollback(self) -> None:
        tx, conn = self._tx, self._conn
        self._conn = None
        self._tx = None
        self._store = None
        if tx is not None and tx.is_active:
            try:
                tx.rollback()
            finally:
                if conn is not None:
                    conn.close()
        elif conn is not None:
            conn.close()

    def _require_store(self) -> _SqlAlchemyPullRequestStore:
        if self._store is None:
            raise RuntimeError("unit of work not begun")
        return self._store

    def get_by_idempotency_key(self, idempotency_key: str) -> PullRequestRecord | None:
        return self._require_store().get_by_idempotency_key(idempotency_key)

    def get_by_natural_key(
        self,
        repository_full_name: str,
        source_branch: str,
        base_branch: str,
        commit_sha: str,
    ) -> PullRequestRecord | None:
        return self._require_store().get_by_natural_key(repository_full_name, source_branch, base_branch, commit_sha)

    def get_by_github_number(self, repository_full_name: str, number: int) -> PullRequestRecord | None:
        return self._require_store().get_by_github_number(repository_full_name, number)

    def insert(self, record: PullRequestRecord) -> None:
        self._require_store().insert(record)

    def update(self, record: PullRequestRecord) -> None:
        self._require_store().update(record)

    def append_event(self, event: PullRequestEventRecord) -> None:
        self._require_store().append_event(event)


class SqlAlchemyPullRequestStoreUnitOfWorkFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self) -> SqlAlchemyPullRequestStoreUnitOfWork:
        return SqlAlchemyPullRequestStoreUnitOfWork(self._engine)
