from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine, RowMapping, Transaction, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from ....domain.errors import WorkspaceConflictError
from ....domain.model import RepositoryWorkspace, WorkspaceCommit
from ....domain.value_objects import RegisteredRepository, WorkspaceStatus
from .tables import registered_repositories, repository_workspaces, workspace_commits


def _dt(row: RowMapping, key: str) -> datetime | None:
    value = row[key]
    if value is None:
        return None
    if not isinstance(value, datetime):
        raise TypeError(f"{key} must be datetime")
    return value


def _str_list(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value)


class SqlAlchemyCodeRepositoryUnitOfWork:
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

    # ------------------------------------------------------------ repositories

    def upsert_registered_repository(self, repository: RegisteredRepository) -> None:
        statement = (
            pg_insert(registered_repositories)
            .values(
                repository_id=repository.repository_id,
                full_name=repository.full_name,
                clone_source=repository.clone_source,
                default_branch=repository.default_branch,
                active=repository.active,
                created_at=repository.created_at,
            )
            .on_conflict_do_update(
                index_elements=["repository_id"],
                set_={
                    "full_name": repository.full_name,
                    "clone_source": repository.clone_source,
                    "default_branch": repository.default_branch,
                    "active": repository.active,
                },
            )
        )
        self.conn.execute(statement)

    def get_registered_repository(self, repository_id: int) -> RegisteredRepository | None:
        row = (
            self.conn.execute(
                select(registered_repositories).where(registered_repositories.c.repository_id == repository_id)
            )
            .mappings()
            .first()
        )
        if row is None:
            return None
        created_at = _dt(row, "created_at")
        assert created_at is not None
        return RegisteredRepository(
            repository_id=int(row["repository_id"]),
            full_name=str(row["full_name"]),
            clone_source=str(row["clone_source"]),
            default_branch=str(row["default_branch"]),
            active=bool(row["active"]),
            created_at=created_at,
        )

    # ------------------------------------------------------------- workspaces

    def get_workspace(self, workflow_run_id: UUID, *, for_update: bool = False) -> RepositoryWorkspace | None:
        statement = select(repository_workspaces).where(repository_workspaces.c.workflow_run_id == workflow_run_id)
        if for_update:
            statement = statement.with_for_update()
        row = self.conn.execute(statement).mappings().first()
        return self._workspace_from_row(row) if row is not None else None

    def get_workspace_by_id(self, workspace_id: UUID, *, for_update: bool = False) -> RepositoryWorkspace | None:
        statement = select(repository_workspaces).where(repository_workspaces.c.id == workspace_id)
        if for_update:
            statement = statement.with_for_update()
        row = self.conn.execute(statement).mappings().first()
        return self._workspace_from_row(row) if row is not None else None

    def insert_workspace(self, workspace: RepositoryWorkspace) -> bool:
        row = self.conn.execute(
            pg_insert(repository_workspaces)
            .values(
                id=workspace.id,
                workflow_run_id=workspace.workflow_run_id,
                repository_id=workspace.repository_id,
                repository_full_name=workspace.repository_full_name,
                base_branch=workspace.base_branch,
                base_commit_sha=workspace.base_commit_sha,
                branch_name=workspace.branch_name,
                workspace_ref=workspace.workspace_ref,
                status=workspace.status.value,
                head_commit_sha=workspace.head_commit_sha,
                revision=workspace.revision,
                created_at=workspace.created_at,
                updated_at=workspace.updated_at,
                ready_at=workspace.ready_at,
                completed_at=workspace.completed_at,
                cleanup_requested_at=workspace.cleanup_requested_at,
                cleaned_at=workspace.cleaned_at,
                failure_code=workspace.failure_code,
            )
            .on_conflict_do_nothing(index_elements=["workflow_run_id"])
            .returning(repository_workspaces.c.id)
        ).first()
        return row is not None

    def save_workspace(self, workspace: RepositoryWorkspace) -> None:
        previous_revision = workspace.revision - 1
        result = self.conn.execute(
            update(repository_workspaces)
            .where(
                repository_workspaces.c.id == workspace.id,
                repository_workspaces.c.revision == previous_revision,
            )
            .values(
                base_commit_sha=workspace.base_commit_sha,
                status=workspace.status.value,
                head_commit_sha=workspace.head_commit_sha,
                revision=workspace.revision,
                updated_at=workspace.updated_at,
                ready_at=workspace.ready_at,
                completed_at=workspace.completed_at,
                cleanup_requested_at=workspace.cleanup_requested_at,
                cleaned_at=workspace.cleaned_at,
                failure_code=workspace.failure_code,
            )
        )
        if int(result.rowcount or 0) != 1:
            raise WorkspaceConflictError("workspace revision conflict")

    # ---------------------------------------------------------------- commits

    def get_commit_by_idempotency(self, workspace_id: UUID, idempotency_key: str) -> WorkspaceCommit | None:
        row = (
            self.conn.execute(
                select(workspace_commits).where(
                    workspace_commits.c.workspace_id == workspace_id,
                    workspace_commits.c.idempotency_key == idempotency_key,
                )
            )
            .mappings()
            .first()
        )
        return self._commit_from_row(row) if row is not None else None

    def get_commit_by_sha(self, workspace_id: UUID, commit_sha: str) -> WorkspaceCommit | None:
        row = (
            self.conn.execute(
                select(workspace_commits).where(
                    workspace_commits.c.workspace_id == workspace_id,
                    workspace_commits.c.commit_sha == commit_sha,
                )
            )
            .mappings()
            .first()
        )
        return self._commit_from_row(row) if row is not None else None

    def insert_commit(self, commit: WorkspaceCommit) -> bool:
        row = self.conn.execute(
            pg_insert(workspace_commits)
            .values(
                id=commit.id,
                workspace_id=commit.workspace_id,
                workflow_run_id=commit.workflow_run_id,
                branch_name=commit.branch_name,
                commit_sha=commit.commit_sha,
                parent_commit_sha=commit.parent_commit_sha,
                message=commit.message,
                task_keys=list(commit.task_keys),
                agent_role=commit.agent_role,
                files_changed=list(commit.files_changed),
                change_hash=commit.change_hash,
                idempotency_key=commit.idempotency_key,
                created_at=commit.created_at,
            )
            .on_conflict_do_nothing()
            .returning(workspace_commits.c.id)
        ).first()
        return row is not None

    @staticmethod
    def _workspace_from_row(row: RowMapping) -> RepositoryWorkspace:
        return RepositoryWorkspace(
            id=UUID(str(row["id"])),
            workflow_run_id=UUID(str(row["workflow_run_id"])),
            repository_id=int(row["repository_id"]),
            repository_full_name=str(row["repository_full_name"]),
            base_branch=str(row["base_branch"]),
            base_commit_sha=str(row["base_commit_sha"]) if row["base_commit_sha"] is not None else None,
            branch_name=str(row["branch_name"]),
            workspace_ref=str(row["workspace_ref"]),
            status=WorkspaceStatus(str(row["status"])),
            head_commit_sha=str(row["head_commit_sha"]) if row["head_commit_sha"] is not None else None,
            revision=int(row["revision"]),
            created_at=_require_datetime(row, "created_at"),
            updated_at=_require_datetime(row, "updated_at"),
            ready_at=_dt(row, "ready_at"),
            completed_at=_dt(row, "completed_at"),
            cleanup_requested_at=_dt(row, "cleanup_requested_at"),
            cleaned_at=_dt(row, "cleaned_at"),
            failure_code=str(row["failure_code"]) if row["failure_code"] is not None else None,
        )

    @staticmethod
    def _commit_from_row(row: RowMapping) -> WorkspaceCommit:
        return WorkspaceCommit(
            id=UUID(str(row["id"])),
            workspace_id=UUID(str(row["workspace_id"])),
            workflow_run_id=UUID(str(row["workflow_run_id"])),
            branch_name=str(row["branch_name"]),
            commit_sha=str(row["commit_sha"]),
            parent_commit_sha=str(row["parent_commit_sha"]),
            message=str(row["message"]),
            task_keys=_str_list(row["task_keys"]),
            agent_role=str(row["agent_role"]),
            files_changed=_str_list(row["files_changed"]),
            change_hash=str(row["change_hash"]),
            idempotency_key=str(row["idempotency_key"]),
            created_at=_require_datetime(row, "created_at"),
        )


def _require_datetime(row: RowMapping, key: str) -> datetime:
    value = _dt(row, key)
    if value is None:
        raise TypeError(f"{key} is required")
    return value


class SqlAlchemyCodeRepositoryUnitOfWorkFactory:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def create(self) -> SqlAlchemyCodeRepositoryUnitOfWork:
        return SqlAlchemyCodeRepositoryUnitOfWork(self._engine)
