from __future__ import annotations

import json
import os
import shutil
import stat
import time
from hashlib import sha256
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from ...shared.clock import Clock
from ...shared.ids import IdGenerator
from ...shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ..domain.errors import (
    CodeRepositoryError,
    GitOperationError,
    NoChangesToCommitError,
    RepositoryNotRegisteredError,
    UnsafePathError,
    WorkspaceNotFoundError,
    WorkspaceStateError,
)
from ..domain.model import RepositoryWorkspace, WorkspaceCommit
from ..domain.value_objects import (
    WorkspaceStatus,
    validate_branch_name,
    validate_clone_source,
    validate_repository_full_name,
)
from .contracts import (
    CommitWorkspaceCommand,
    RegisteredRepositoryView,
    RegisterRepositoryCommand,
    WorkspaceCommitView,
    WorkspaceFileWriteResult,
    WorkspaceView,
)
from .ports import (
    CodeRepositoryLogger,
    CodeRepositoryMetrics,
    CodeRepositoryUnitOfWorkFactory,
    GitBackendPort,
    NoOpCodeRepositoryMetrics,
    NullCodeRepositoryLogger,
    WorkspaceExecutionInfo,
    WorkspaceLimits,
)


def _canonical_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    return "sha256:" + sha256(encoded).hexdigest()


def _workspace_view(workspace: RepositoryWorkspace) -> WorkspaceView:
    return WorkspaceView(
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


def _commit_view(commit: WorkspaceCommit, *, created: bool = True) -> WorkspaceCommitView:
    return WorkspaceCommitView(
        id=commit.id,
        workspace_id=commit.workspace_id,
        workflow_run_id=commit.workflow_run_id,
        branch_name=commit.branch_name,
        commit_sha=commit.commit_sha,
        parent_commit_sha=commit.parent_commit_sha,
        message=commit.message,
        task_keys=commit.task_keys,
        agent_role=commit.agent_role,
        files_changed=commit.files_changed,
        change_hash=commit.change_hash,
        created_at=commit.created_at,
        created=created,
    )


def _registered_view(repo: Any) -> RegisteredRepositoryView:
    return RegisteredRepositoryView(
        repository_id=repo.repository_id,
        full_name=repo.full_name,
        clone_source=repo.clone_source,
        default_branch=repo.default_branch,
        active=repo.active,
        created_at=repo.created_at,
    )


def _remove_tree(path: Path) -> None:
    def _handle(func: Any, target: str, exc: BaseException | None) -> None:
        del exc
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)
            func(target)
        except OSError:
            raise

    shutil.rmtree(path, onexc=_handle)


class RepositoryWorkspaceService:
    """Services applicatifs Code Repository : dépôts enregistrés, workspaces Git isolés, commits, outils fichiers."""

    def __init__(
        self,
        *,
        uow_factory: CodeRepositoryUnitOfWorkFactory,
        git_backend: GitBackendPort,
        workspace_root: Path,
        clock: Clock,
        id_generator: IdGenerator,
        limits: WorkspaceLimits | None = None,
        logger: CodeRepositoryLogger | None = None,
        metrics: CodeRepositoryMetrics | None = None,
        tracer: TechnicalTracer | None = None,
    ) -> None:
        if workspace_root.is_symlink():
            raise UnsafePathError("workspace root must not be a symlink")
        root = workspace_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        if root.is_symlink() or not root.is_dir():
            raise UnsafePathError("workspace root must be a real directory")
        self._uow_factory = uow_factory
        self._git = git_backend
        self._root = root
        self._clock = clock
        self._ids = id_generator
        self._limits = limits if limits is not None else WorkspaceLimits()
        self._logger: CodeRepositoryLogger = logger if logger is not None else NullCodeRepositoryLogger()
        self._metrics: CodeRepositoryMetrics = metrics if metrics is not None else NoOpCodeRepositoryMetrics()
        self._tracer = tracer if tracer is not None else NoOpTracer()

    # ----------------------------------------------------------- repositories

    def register_repository(self, command: RegisterRepositoryCommand) -> RegisteredRepositoryView:
        source = validate_clone_source(command.clone_source)
        full_name = validate_repository_full_name(command.full_name)
        default_branch = validate_branch_name(command.default_branch, allow_protected=True)
        if source.startswith("https://"):
            pass
        else:
            local_path = Path(source)
            if not local_path.is_dir():
                raise RepositoryNotRegisteredError("registered local repository path does not exist")
        from ..domain.value_objects import RegisteredRepository

        now = self._clock.now()
        repository = RegisteredRepository(
            repository_id=command.repository_id,
            full_name=full_name,
            clone_source=source,
            default_branch=default_branch,
            active=command.active,
            created_at=now,
        )
        uow = self._uow_factory.create()
        uow.begin()
        try:
            uow.upsert_registered_repository(repository)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        self._logger.info(
            "repository_registered",
            repository_id=repository.repository_id,
            full_name=repository.full_name,
            active=repository.active,
        )
        return _registered_view(repository)

    def get_registered_repository(self, repository_id: int) -> RegisteredRepositoryView | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            repo = uow.get_registered_repository(repository_id)
            uow.commit()
            return _registered_view(repo) if repo is not None else None
        except Exception:
            uow.rollback()
            raise

    # ------------------------------------------------------------- workspaces

    def ensure_workspace(self, workflow_run_id: UUID, repository_id: int) -> WorkspaceView:
        started = time.perf_counter()
        with self._tracer.start_span(
            "workspace.create",
            span_attributes(
                workflow_run_id=str(workflow_run_id),
                repository_id=repository_id,
            ),
        ) as span:
            now = self._clock.now()
            uow = self._uow_factory.create()
            uow.begin()
            try:
                existing = uow.get_workspace(workflow_run_id, for_update=True)
                if existing is not None:
                    if existing.status in (
                        WorkspaceStatus.READY,
                        WorkspaceStatus.ACTIVE,
                        WorkspaceStatus.COMPLETED,
                    ):
                        path = self._workspace_path(existing)
                        if not path.is_dir() or path.is_symlink():
                            raise WorkspaceStateError("workspace directory is missing")
                        view = _workspace_view(existing)
                        uow.commit()
                        span.set_attribute("workspace_id", str(existing.id))
                        span.set_attribute("status", existing.status.value)
                        return view
                    if existing.status is not WorkspaceStatus.CREATING:
                        raise WorkspaceStateError(f"workspace cannot be ensured from status {existing.status.value}")
                    workspace = existing
                    repo = uow.get_registered_repository(workspace.repository_id)
                    if repo is None or not repo.active:
                        raise RepositoryNotRegisteredError(
                            f"repository {workspace.repository_id} is not registered or inactive"
                        )
                    uow.commit()
                else:
                    repo = uow.get_registered_repository(repository_id)
                    if repo is None or not repo.active:
                        raise RepositoryNotRegisteredError(f"repository {repository_id} is not registered or inactive")
                    path = self._root / str(workflow_run_id)
                    if path.exists() or path.is_symlink():
                        raise UnsafePathError("workspace path already exists for a new workspace")
                    workspace = RepositoryWorkspace.create_pending(
                        workspace_id=self._ids.new_uuid(),
                        workflow_run_id=workflow_run_id,
                        repository_id=repo.repository_id,
                        repository_full_name=repo.full_name,
                        base_branch=repo.default_branch,
                        now=now,
                    )
                    if not uow.insert_workspace(workspace):
                        uow.rollback()
                        return self.ensure_workspace(workflow_run_id, repository_id)
                    uow.commit()
            except Exception:
                uow.rollback()
                raise
            destination = self._workspace_path(workspace)
            if destination.is_symlink():
                raise UnsafePathError("workspace destination is a symlink")
            if destination.exists():
                if workspace.status is WorkspaceStatus.CREATING:
                    _remove_tree(destination)
                else:  # pragma: no cover - defensive
                    raise UnsafePathError("workspace destination already exists")
            try:
                with self._tracer.start_span(
                    "repository.clone",
                    span_attributes(
                        workflow_run_id=str(workflow_run_id),
                        workspace_id=str(workspace.id),
                        repository_id=workspace.repository_id,
                        base_branch=workspace.base_branch,
                    ),
                ):
                    prepare = self._git.clone_and_prepare_branch(
                        source=repo.clone_source,
                        destination=destination,
                        base_branch=workspace.base_branch,
                        branch_name=workspace.branch_name,
                    )
                with self._tracer.start_span(
                    "repository.branch.create",
                    span_attributes(
                        workflow_run_id=str(workflow_run_id),
                        workspace_id=str(workspace.id),
                        branch_name=workspace.branch_name,
                        base_commit_sha=prepare.base_commit_sha,
                    ),
                ):
                    pass
            except Exception as exc:
                error_code = exc.error_code if isinstance(exc, GitOperationError) else type(exc).__name__
                self._mark_failed_quietly(workflow_run_id, error_code)
                if destination.exists() and not destination.is_symlink():
                    try:
                        _remove_tree(destination)
                    except OSError:
                        pass
                self._logger.error(
                    "workspace_create_failed",
                    workflow_run_id=str(workflow_run_id),
                    repository_id=repository_id,
                    error_code=error_code,
                )
                if isinstance(exc, CodeRepositoryError):
                    raise
                raise GitOperationError(
                    "workspace repository clone failed", error_code="WORKSPACE_CLONE_FAILED"
                ) from exc
            uow = self._uow_factory.create()
            uow.begin()
            try:
                locked = uow.get_workspace(workflow_run_id, for_update=True)
                if locked is None:
                    raise WorkspaceNotFoundError("workspace disappeared during creation")
                ready = locked.mark_ready(prepare.base_commit_sha, self._clock.now())
                uow.save_workspace(ready)
                uow.commit()
            except Exception:
                uow.rollback()
                raise
            elapsed = time.perf_counter() - started
            self._metrics.increment("workspaces_created_total")
            self._metrics.observe_seconds("workspace_create_seconds", elapsed)
            self._logger.info(
                "workspace_created",
                workflow_run_id=str(workflow_run_id),
                workspace_id=str(ready.id),
                branch_name=ready.branch_name,
                base_commit_sha=ready.base_commit_sha,
                correlation_id=ready.branch_name,
            )
            span.set_attribute("workspace_id", str(ready.id))
            span.set_attribute("status", ready.status.value)
            span.set_attribute("branch_name", ready.branch_name)
            return _workspace_view(ready)

    def _mark_failed_quietly(self, workflow_run_id: UUID, error_code: str) -> None:
        try:
            uow = self._uow_factory.create()
            uow.begin()
            current = uow.get_workspace(workflow_run_id, for_update=True)
            if current is not None and current.status in (
                WorkspaceStatus.CREATING,
                WorkspaceStatus.READY,
                WorkspaceStatus.ACTIVE,
            ):
                updated = current.fail(error_code, self._clock.now())
                uow.save_workspace(updated)
            uow.commit()
        except Exception:
            try:
                uow.rollback()
            except Exception:
                pass

    def activate_workspace(self, workflow_run_id: UUID) -> WorkspaceView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace(workflow_run_id, for_update=True)
            if workspace is None:
                raise WorkspaceNotFoundError("workspace not found")
            path = self._workspace_path(workspace)
            if not path.is_dir() or path.is_symlink():
                raise WorkspaceStateError("workspace directory is missing")
            activated = workspace.activate(self._clock.now())
            if activated is not workspace:
                uow.save_workspace(activated)
            uow.commit()
            return _workspace_view(activated)
        except Exception:
            uow.rollback()
            raise

    def get_workspace(self, workflow_run_id: UUID) -> WorkspaceView | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace(workflow_run_id)
            uow.commit()
            return _workspace_view(workspace) if workspace is not None else None
        except Exception:
            uow.rollback()
            raise

    def get_workspace_diff(self, workflow_run_id: UUID, *, max_chars: int = 60_000) -> str:
        if max_chars <= 0:
            raise WorkspaceStateError("diff max_chars must be positive")
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace(workflow_run_id)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        if workspace is None:
            raise WorkspaceNotFoundError("workspace not found")
        if workspace.base_commit_sha is None or workspace.head_commit_sha is None:
            raise WorkspaceStateError("workspace has no commit range")
        path = self._workspace_path(workspace)
        if not path.is_dir() or path.is_symlink():
            raise WorkspaceStateError("workspace directory is missing")
        return self._git.diff_range(
            path,
            workspace.base_commit_sha,
            workspace.head_commit_sha,
            max_chars=max_chars,
        )

    def complete_workspace(self, workflow_run_id: UUID) -> WorkspaceView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace(workflow_run_id, for_update=True)
            if workspace is None:
                raise WorkspaceNotFoundError("workspace not found")
            completed = workspace.complete(self._clock.now())
            if completed is not workspace:
                uow.save_workspace(completed)
            uow.commit()
            return _workspace_view(completed)
        except Exception:
            uow.rollback()
            raise

    def fail_workspace(self, workflow_run_id: UUID, error_code: str) -> WorkspaceView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace(workflow_run_id, for_update=True)
            if workspace is None:
                raise WorkspaceNotFoundError("workspace not found")
            failed = workspace.fail(error_code, self._clock.now())
            if failed is not workspace:
                uow.save_workspace(failed)
            uow.commit()
            return _workspace_view(failed)
        except Exception:
            uow.rollback()
            raise

    def request_cleanup(self, workflow_run_id: UUID) -> WorkspaceView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace(workflow_run_id, for_update=True)
            if workspace is None:
                raise WorkspaceNotFoundError("workspace not found")
            pending = workspace.request_cleanup(self._clock.now())
            if pending is not workspace:
                uow.save_workspace(pending)
            uow.commit()
            return _workspace_view(pending)
        except Exception:
            uow.rollback()
            raise

    def cleanup_workspace(self, workflow_run_id: UUID) -> WorkspaceView:
        with self._tracer.start_span(
            "workspace.cleanup",
            span_attributes(workflow_run_id=str(workflow_run_id)),
        ) as span:
            uow = self._uow_factory.create()
            uow.begin()
            try:
                workspace = uow.get_workspace(workflow_run_id, for_update=True)
                if workspace is None:
                    raise WorkspaceNotFoundError("workspace not found")
                if workspace.status is WorkspaceStatus.CLEANED:
                    view = _workspace_view(workspace)
                    uow.commit()
                    span.set_attribute("status", "CLEANED")
                    return view
                if workspace.status is not WorkspaceStatus.CLEANUP_PENDING:
                    workspace = workspace.request_cleanup(self._clock.now())
                    uow.save_workspace(workspace)
                uow.commit()
            except Exception:
                uow.rollback()
                raise
            path = self._workspace_path(workspace)
            if path.exists():
                if path.is_symlink():
                    raise UnsafePathError("workspace cleanup refuses a symlink")
                if not path.resolve().is_relative_to(self._root):
                    raise UnsafePathError("workspace cleanup target escapes root")
                _remove_tree(path)
            uow = self._uow_factory.create()
            uow.begin()
            try:
                final_ws = uow.get_workspace(workflow_run_id, for_update=True)
                if final_ws is None:
                    raise WorkspaceNotFoundError("workspace not found during cleanup")
                cleaned = final_ws.mark_cleaned(self._clock.now())
                uow.save_workspace(cleaned)
                uow.commit()
                view = _workspace_view(cleaned)
            except Exception:
                uow.rollback()
                raise
            self._metrics.increment("workspaces_cleaned_total")
            self._logger.info(
                "workspace_cleaned",
                workflow_run_id=str(workflow_run_id),
                workspace_id=str(view.id),
            )
            span.set_attribute("workspace_id", str(view.id))
            span.set_attribute("status", "CLEANED")
            return view

    # ---------------------------------------------------------------- commits

    def commit_workspace(self, command: CommitWorkspaceCommand) -> WorkspaceCommitView:
        with self._tracer.start_span(
            "repository.commit",
            span_attributes(
                workflow_run_id=str(command.workflow_run_id),
                idempotency_key=command.idempotency_key,
            ),
        ) as span:
            message = command.message.strip()
            if not message or len(message) > self._limits.max_commit_message_chars:
                raise WorkspaceStateError("commit message is empty or too long")
            task_keys = tuple(key.strip() for key in command.task_keys if key.strip())[:100]
            now = self._clock.now()
            uow = self._uow_factory.create()
            uow.begin()
            try:
                workspace = uow.get_workspace(command.workflow_run_id, for_update=True)
                if workspace is None:
                    raise WorkspaceNotFoundError("workspace not found")
                existing = uow.get_commit_by_idempotency(workspace.id, command.idempotency_key)
                if existing is not None:
                    uow.commit()
                    span.set_attribute("commit_sha", existing.commit_sha)
                    span.set_attribute("outcome", "idempotent")
                    return _commit_view(existing, created=False)
                if workspace.status is not WorkspaceStatus.ACTIVE:
                    raise WorkspaceStateError("workspace must be ACTIVE to commit")
                if workspace.base_commit_sha is None:
                    raise WorkspaceStateError("workspace has no base commit")
                path = self._workspace_path(workspace)
                if not path.is_dir() or path.is_symlink():
                    raise WorkspaceStateError("workspace directory is missing")
                if self._git.has_uncommitted_changes(path):
                    snapshot = self._git.commit_all(path, message=message)
                else:
                    head = self._git.current_head(path)
                    if head == workspace.head_commit_sha:
                        previous = uow.get_commit_by_sha(workspace.id, head)
                        if previous is not None:
                            uow.commit()
                            span.set_attribute("commit_sha", previous.commit_sha)
                            span.set_attribute("outcome", "existing_head")
                            return _commit_view(previous, created=False)
                        raise NoChangesToCommitError("no changes to commit in workspace")
                    snapshot = self._git.inspect_head(path)
                parent = snapshot.parent_commit_sha
                if parent == snapshot.commit_sha and workspace.base_commit_sha is not None:
                    parent = workspace.base_commit_sha
                files = tuple(sorted(set(snapshot.files_changed)))
                change_hash = _canonical_hash(
                    {
                        "workflow_run_id": str(workspace.workflow_run_id),
                        "branch_name": workspace.branch_name,
                        "commit_sha": snapshot.commit_sha,
                        "parent_commit_sha": parent,
                        "files_changed": list(files),
                        "task_keys": list(task_keys),
                    }
                )
                commit = WorkspaceCommit(
                    id=self._ids.new_uuid(),
                    workspace_id=workspace.id,
                    workflow_run_id=workspace.workflow_run_id,
                    branch_name=workspace.branch_name,
                    commit_sha=snapshot.commit_sha,
                    parent_commit_sha=parent,
                    message=(snapshot.message or message)[: self._limits.max_commit_message_chars],
                    task_keys=task_keys,
                    agent_role=command.agent_role,
                    files_changed=files,
                    change_hash=change_hash,
                    idempotency_key=command.idempotency_key,
                    created_at=now,
                )
                inserted = uow.insert_commit(commit)
                if not inserted:
                    existing = uow.get_commit_by_sha(workspace.id, commit.commit_sha) or uow.get_commit_by_idempotency(
                        workspace.id, command.idempotency_key
                    )
                    if existing is None:
                        raise WorkspaceStateError("commit record conflict")
                    uow.commit()
                    return _commit_view(existing, created=False)
                updated = workspace.record_commit(commit.commit_sha, now)
                uow.save_workspace(updated)
                uow.commit()
            except Exception:
                uow.rollback()
                raise
            span.set_attribute("workspace_id", str(workspace.id))
            span.set_attribute("commit_sha", commit.commit_sha)
            span.set_attribute("outcome", "committed")
            self._metrics.increment("repository_commits_total")
            self._logger.info(
                "repository_commit_recorded",
                workflow_run_id=str(workspace.workflow_run_id),
                workspace_id=str(workspace.id),
                commit_sha=commit.commit_sha,
                files_changed=len(commit.files_changed),
            )
            return _commit_view(commit)

    # ------------------------------------------------------- workspace tools

    def list_files(self, workspace_id: UUID, relative_path: str = ".") -> tuple[str, ...]:
        workspace, root = self._load_workspace_for_tool(workspace_id, writable=False)
        del workspace
        base, _ = self._safe_path(root, relative_path)
        if not base.exists() or not base.is_dir():
            raise UnsafePathError("directory not found in workspace")
        result: list[str] = []
        for current, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(
                name for name in dirnames if name != ".git" and not (Path(current) / name).is_symlink()
            )
            for filename in sorted(filenames):
                candidate = Path(current) / filename
                if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
                    continue
                rel = candidate.relative_to(root).as_posix()
                if rel.startswith(".git/") or rel == ".git":
                    continue
                result.append(rel)
                if len(result) >= self._limits.max_list_entries:
                    return tuple(result)
        return tuple(result)

    def read_file(self, workspace_id: UUID, relative_path: str) -> str:
        _, root = self._load_workspace_for_tool(workspace_id, writable=False)
        target, parts = self._safe_path(root, relative_path)
        if not parts or parts[-1].lower() == ".git" or ".git" in (part.lower() for part in parts):
            raise UnsafePathError("cannot read .git metadata")
        if not target.exists() or not target.is_file():
            raise UnsafePathError("file not found in workspace")
        if target.stat().st_size > self._limits.max_file_bytes:
            raise WorkspaceStateError("file exceeds workspace read limit")
        raw = target.read_bytes()
        if b"\x00" in raw:
            raise WorkspaceStateError("binary file is not readable as text")
        return raw.decode("utf-8", errors="replace")

    def search_text(self, workspace_id: UUID, query: str) -> tuple[str, ...]:
        if not query or len(query) > 200:
            raise UnsafePathError("search query is invalid")
        _, root = self._load_workspace_for_tool(workspace_id, writable=False)
        matches: list[str] = []
        for current, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                name for name in dirnames if name != ".git" and not (Path(current) / name).is_symlink()
            )
            for filename in sorted(filenames):
                candidate = Path(current) / filename
                if candidate.is_symlink() or not candidate.is_file():
                    continue
                try:
                    if candidate.stat().st_size > self._limits.max_search_file_bytes:
                        continue
                    raw = candidate.read_bytes()
                except OSError:
                    continue
                if b"\x00" in raw:
                    continue
                rel = candidate.relative_to(root).as_posix()
                for line_number, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), start=1):
                    if query in line:
                        matches.append(f"{rel}:{line_number}: {line[:500]}")
                        if len(matches) >= self._limits.max_search_results:
                            return tuple(matches)
        return tuple(matches)

    def write_file(
        self,
        workspace_id: UUID,
        relative_path: str,
        content: str,
        *,
        create_only: bool = False,
    ) -> WorkspaceFileWriteResult:
        with self._tracer.start_span(
            "tool.call",
            span_attributes(tool_name="repo.write", workspace_id=str(workspace_id)),
        ) as span:
            _, root = self._load_workspace_for_tool(workspace_id, writable=True)
            encoded = content.encode("utf-8")
            if len(encoded) > self._limits.max_file_bytes:
                raise WorkspaceStateError("file content exceeds workspace write limit")
            target, parts = self._safe_path(root, relative_path)
            if not parts or ".git" in (part.lower() for part in parts):
                raise UnsafePathError("cannot write .git metadata or workspace root")
            if target.is_symlink():
                raise UnsafePathError("refusing to write through a symlink")
            existed = target.exists()
            if create_only and existed:
                raise WorkspaceStateError("file already exists")
            parent = target.parent
            parent.mkdir(parents=True, exist_ok=True)
            if parent.is_symlink() or not parent.resolve().is_relative_to(root):
                raise UnsafePathError("parent directory escapes workspace")
            for parent_part in parent.relative_to(root).parts:
                if (root / parent_part).is_symlink():
                    raise UnsafePathError("symlink parent directory is forbidden")
            temp = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
            try:
                temp.write_bytes(encoded)
                os.replace(temp, target)
            finally:
                if temp.exists():
                    temp.unlink(missing_ok=True)
            span.set_attribute("outcome", "written")
            return WorkspaceFileWriteResult(
                path=target.relative_to(root).as_posix(),
                size_bytes=len(encoded),
                created=not existed,
            )

    def get_workspace_by_id(self, workspace_id: UUID) -> WorkspaceView:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace_by_id(workspace_id)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        if workspace is None:
            raise WorkspaceNotFoundError("workspace not found")
        return _workspace_view(workspace)

    def get_execution_info(self, workspace_id: UUID) -> WorkspaceExecutionInfo | None:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace_by_id(workspace_id)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        if (
            workspace is None
            or workspace.status not in (WorkspaceStatus.READY, WorkspaceStatus.ACTIVE, WorkspaceStatus.COMPLETED)
            or workspace.base_commit_sha is None
            or workspace.head_commit_sha is None
        ):
            return None
        path = self._workspace_path(workspace)
        if not path.is_dir() or path.is_symlink():
            return None
        try:
            current = self._git.current_head(path)
            clean = current == workspace.head_commit_sha and not self._git.has_uncommitted_changes(path)
        except GitOperationError:
            clean = False
        return WorkspaceExecutionInfo(
            workspace_id=workspace.id,
            workflow_run_id=workspace.workflow_run_id,
            branch_name=workspace.branch_name,
            base_commit_sha=workspace.base_commit_sha,
            head_commit_sha=workspace.head_commit_sha,
            host_path=path,
            clean=clean,
            status=workspace.status.value,
        )

    def _load_workspace_for_tool(self, workspace_id: UUID, *, writable: bool) -> tuple[RepositoryWorkspace, Path]:
        uow = self._uow_factory.create()
        uow.begin()
        try:
            workspace = uow.get_workspace_by_id(workspace_id)
            uow.commit()
        except Exception:
            uow.rollback()
            raise
        if workspace is None:
            raise WorkspaceNotFoundError("workspace not found")
        if writable:
            if workspace.status is not WorkspaceStatus.ACTIVE:
                raise WorkspaceStateError("workspace must be ACTIVE for write operations")
        elif workspace.status not in (
            WorkspaceStatus.READY,
            WorkspaceStatus.ACTIVE,
            WorkspaceStatus.COMPLETED,
        ):
            raise WorkspaceStateError(f"workspace is not readable in status {workspace.status.value}")
        root = self._workspace_path(workspace)
        if not root.is_dir() or root.is_symlink():
            raise WorkspaceStateError("workspace directory is missing")
        return workspace, root

    def _workspace_path(self, workspace: RepositoryWorkspace) -> Path:
        if workspace.workspace_ref != str(workspace.workflow_run_id):
            raise UnsafePathError("workspace reference does not match workflow run")
        candidate = self._root / workspace.workspace_ref
        if candidate.is_symlink():
            raise UnsafePathError("workspace path must not be a symlink")
        resolved = candidate.resolve(strict=False)
        if resolved != self._root / workspace.workspace_ref or not resolved.is_relative_to(self._root):
            raise UnsafePathError("workspace path escapes configured root")
        return candidate

    def _safe_path(self, root: Path, raw_path: str) -> tuple[Path, tuple[str, ...]]:
        if not isinstance(raw_path, str) or any(ord(char) < 32 or ord(char) == 127 for char in raw_path):
            raise UnsafePathError("path contains control characters")
        if "\\" in raw_path or raw_path.startswith("/") or raw_path.startswith("~"):
            raise UnsafePathError("path must be a relative POSIX path inside the workspace")
        if raw_path in ("", "."):
            return root, ()
        if "://" in raw_path or ":" in raw_path.split("/", 1)[0]:
            raise UnsafePathError("absolute or URL paths are forbidden")
        parts = tuple(raw_path.split("/"))
        if any(part in ("", ".", "..") for part in parts):
            raise UnsafePathError("path traversal is forbidden")
        if any(part.lower() == ".git" for part in parts):
            raise UnsafePathError(".git metadata access is forbidden")
        current = root
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise UnsafePathError("symlink access is forbidden")
            resolved = current.resolve(strict=False)
            if resolved != root and not resolved.is_relative_to(root):
                raise UnsafePathError("path escapes workspace root")
        return current, parts
