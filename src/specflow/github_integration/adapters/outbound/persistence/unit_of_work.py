from __future__ import annotations

from sqlalchemy import Connection, Engine, Transaction

from .repositories import (
    SqlAlchemyIssueIntakeRepository,
    SqlAlchemyOutboxRepository,
    SqlAlchemyWebhookDeliveryRepository,
)


class SqlAlchemyUnitOfWork:
    """Unité de travail PostgreSQL : une connexion, une transaction, repositories liés."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._conn: Connection | None = None
        self._tx: Transaction | None = None
        self._deliveries: SqlAlchemyWebhookDeliveryRepository | None = None
        self._intakes: SqlAlchemyIssueIntakeRepository | None = None
        self._outbox: SqlAlchemyOutboxRepository | None = None

    def begin(self) -> None:
        if self._tx is not None:
            raise RuntimeError("unit of work already begun")
        connection = self._engine.connect()
        self._conn = connection
        self._tx = connection.begin()
        self._deliveries = SqlAlchemyWebhookDeliveryRepository(connection)
        self._intakes = SqlAlchemyIssueIntakeRepository(connection)
        self._outbox = SqlAlchemyOutboxRepository(connection)

    def commit(self) -> None:
        if self._tx is None or self._conn is None:
            raise RuntimeError("unit of work not begun")
        tx = self._tx
        conn = self._conn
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
        tx = self._tx
        conn = self._conn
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
        self._deliveries = None
        self._intakes = None
        self._outbox = None

    @property
    def deliveries(self) -> SqlAlchemyWebhookDeliveryRepository:
        if self._deliveries is None:
            raise RuntimeError("unit of work not begun")
        return self._deliveries

    @property
    def intakes(self) -> SqlAlchemyIssueIntakeRepository:
        if self._intakes is None:
            raise RuntimeError("unit of work not begun")
        return self._intakes

    @property
    def outbox(self) -> SqlAlchemyOutboxRepository:
        if self._outbox is None:
            raise RuntimeError("unit of work not begun")
        return self._outbox


class SqlAlchemyUnitOfWorkFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self) -> SqlAlchemyUnitOfWork:
        return SqlAlchemyUnitOfWork(self._engine)
