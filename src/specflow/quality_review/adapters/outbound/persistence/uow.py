from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, RowMapping, Transaction, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ....application.contracts import TestRunResult
from .tables import evidence_bundles, test_runs


class SqlAlchemyQualityUnitOfWork:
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
            self._conn = None
            self._tx = None

    def rollback(self) -> None:
        tx, conn = self._tx, self._conn
        self._conn = None
        self._tx = None
        if tx is not None and tx.is_active:
            try:
                tx.rollback()
            finally:
                if conn is not None:
                    conn.close()
        elif conn is not None:
            conn.close()

    @property
    def conn(self) -> Connection:
        if self._conn is None:
            raise RuntimeError("unit of work not begun")
        return self._conn

    def get_test_run_by_idempotency(self, idempotency_key: str) -> TestRunResult | None:
        row = (
            self.conn.execute(select(test_runs).where(test_runs.c.idempotency_key == idempotency_key))
            .mappings()
            .first()
        )
        return self._result_from_row(row, created=False) if row is not None else None

    def get_test_run_by_id(self, run_id: UUID) -> TestRunResult | None:
        row = self.conn.execute(select(test_runs).where(test_runs.c.id == run_id)).mappings().first()
        return self._result_from_row(row, created=False) if row is not None else None

    def list_test_runs(self, workflow_run_id: UUID) -> list[TestRunResult]:
        rows = (
            self.conn.execute(
                select(test_runs)
                .where(test_runs.c.workflow_run_id == workflow_run_id)
                .order_by(test_runs.c.created_at, test_runs.c.id)
            )
            .mappings()
            .all()
        )
        return [self._result_from_row(row, created=False) for row in rows]

    def save_test_run(
        self,
        result: TestRunResult,
        *,
        idempotency_key: str,
        policy_version: str,
        bundle: dict[str, Any],
    ) -> None:
        inserted = self.conn.execute(
            pg_insert(test_runs)
            .values(
                id=result.run_id,
                workflow_run_id=result.workflow_run_id,
                workspace_id=result.workspace_id,
                commit_sha=result.commit_sha,
                command_id=result.command_id,
                outcome=result.outcome.value,
                exit_code=result.exit_code,
                duration_ms=result.duration_ms,
                tests_total=result.tests_total,
                tests_passed=result.tests_passed,
                tests_failed=result.tests_failed,
                tests_skipped=result.tests_skipped,
                summary=result.summary,
                stdout_excerpt=result.stdout_excerpt,
                stderr_excerpt=result.stderr_excerpt,
                error_code=result.error_code,
                evidence_bundle_id=result.evidence_bundle_id,
                test_external_id=result.test_external_id,
                test_content_hash=result.test_content_hash,
                evidence_external_id=result.evidence_external_id,
                evidence_content_hash=result.evidence_content_hash,
                policy_version=policy_version,
                idempotency_key=idempotency_key,
                result_payload=result.model_dump(mode="json"),
                created_at=result.created_at,
            )
            .on_conflict_do_nothing(index_elements=["idempotency_key"])
            .returning(test_runs.c.id)
        ).first()
        if inserted is None:
            return
        self.conn.execute(
            insert(evidence_bundles).values(
                id=result.evidence_bundle_id,
                test_run_id=result.run_id,
                workflow_run_id=result.workflow_run_id,
                commit_sha=result.commit_sha,
                bundle_hash=result.evidence_content_hash,
                bundle=bundle,
                created_at=result.created_at,
            )
        )

    @staticmethod
    def _result_from_row(row: RowMapping, *, created: bool) -> TestRunResult:
        payload = row["result_payload"]
        if not isinstance(payload, dict):
            raise TypeError("result_payload must be an object")
        result = TestRunResult.model_validate(payload)
        return result.model_copy(update={"created": created})


class SqlAlchemyQualityUnitOfWorkFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self) -> SqlAlchemyQualityUnitOfWork:
        return SqlAlchemyQualityUnitOfWork(self._engine)
