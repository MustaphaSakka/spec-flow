from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ...application.ports import (
    GitCommitSnapshot,
    GitCredential,
    GitCredentialProviderPort,
    GitPrepareResult,
)
from ...domain.errors import GitOperationError
from ...domain.value_objects import validate_branch_name, validate_clone_source, validate_commit_sha


@dataclass(frozen=True, slots=True)
class EnvironmentGitCredentialProvider:
    """Credential éphémère depuis l'environnement, uniquement pour un clone HTTPS enregistré."""

    token: str = field(repr=False)
    username: str = "x-access-token"

    def credentials_for(self, source: str) -> GitCredential | None:
        if not source.startswith("https://"):
            return None
        if not self.token.strip():
            return None
        host = source.split("/", 3)[2] if len(source.split("/", 3)) > 2 else ""
        return GitCredential(username=self.username, password=self.token, host=host)


class CliGitBackend:
    """Adaptateur Git local via exécution d'arguments structurés, sans shell ni hook du dépôt."""

    def __init__(
        self,
        *,
        git_binary: str = "git",
        timeout_seconds: float = 60.0,
        credential_provider: GitCredentialProviderPort | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._git = git_binary
        self._timeout = timeout_seconds
        self._credentials = credential_provider
        self._tmp = tempfile.TemporaryDirectory(prefix="specflow-git-")
        config_dir = Path(self._tmp.name)
        self._empty_config = config_dir / "gitconfig"
        self._empty_config.write_text("", encoding="utf-8")
        self._empty_hooks = config_dir / "hooks"
        self._empty_hooks.mkdir()

    def clone_and_prepare_branch(
        self,
        *,
        source: str,
        destination: Path,
        base_branch: str,
        branch_name: str,
    ) -> GitPrepareResult:
        validate_clone_source(source)
        validate_branch_name(base_branch, allow_protected=True)
        validate_branch_name(branch_name)
        if destination.exists():
            raise GitOperationError("workspace destination already exists", error_code="WORKSPACE_PATH_CONFLICT")
        destination.parent.mkdir(parents=True, exist_ok=True)
        credential = self._credentials.credentials_for(source) if self._credentials is not None else None
        clone = self._run(
            ["clone", "--no-checkout", "--no-tags", "--", source, str(destination)],
            credential=credential,
            timeout=self._timeout,
        )
        if clone.returncode != 0:
            raise GitOperationError("git clone failed", error_code="GIT_CLONE_FAILED")
        base_ref = f"refs/remotes/origin/{base_branch}"
        base = self._run(["rev-parse", "--verify", f"{base_ref}^{{commit}}"], cwd=destination)
        if base.returncode != 0:
            raise GitOperationError("base branch not found", error_code="BASE_BRANCH_NOT_FOUND")
        base_sha = validate_commit_sha(base.stdout.strip())
        for ref in (f"refs/remotes/origin/{branch_name}", f"refs/heads/{branch_name}"):
            exists = self._run(["show-ref", "--verify", "--quiet", ref], cwd=destination)
            if exists.returncode == 0:
                raise GitOperationError("work branch already exists", error_code="BRANCH_COLLISION")
        checkout = self._run(["checkout", "-b", branch_name, base_sha], cwd=destination)
        if checkout.returncode != 0:
            raise GitOperationError("work branch creation failed", error_code="GIT_BRANCH_FAILED")
        branch = self._run(["symbolic-ref", "--short", "HEAD"], cwd=destination)
        head = self._run(["rev-parse", "HEAD"], cwd=destination)
        if branch.returncode != 0 or branch.stdout.strip() != branch_name:
            raise GitOperationError("unexpected git branch after preparation", error_code="GIT_BRANCH_MISMATCH")
        head_sha = validate_commit_sha(head.stdout.strip())
        if head_sha != base_sha:
            raise GitOperationError("initial branch commit does not match base", error_code="GIT_BASE_MISMATCH")
        return GitPrepareResult(base_commit_sha=base_sha, branch_name=branch_name, head_commit_sha=head_sha)

    def has_uncommitted_changes(self, workspace_path: Path) -> bool:
        result = self._run(["status", "--porcelain", "--untracked-files=all"], cwd=workspace_path)
        if result.returncode != 0:
            raise GitOperationError("git status failed", error_code="GIT_STATUS_FAILED")
        return bool(result.stdout.strip())

    def commit_all(self, workspace_path: Path, *, message: str) -> GitCommitSnapshot:
        if not message.strip():
            raise GitOperationError("empty commit message", error_code="GIT_EMPTY_MESSAGE")
        add = self._run(["add", "-A", "--", "."], cwd=workspace_path)
        if add.returncode != 0:
            raise GitOperationError("git add failed", error_code="GIT_ADD_FAILED")
        commit = self._run(["commit", "-m", message], cwd=workspace_path)
        if commit.returncode != 0:
            raise GitOperationError("git commit failed", error_code="GIT_COMMIT_FAILED")
        return self.inspect_head(workspace_path)

    def inspect_head(self, workspace_path: Path) -> GitCommitSnapshot:
        head = self._run(["rev-parse", "HEAD"], cwd=workspace_path)
        if head.returncode != 0:
            raise GitOperationError("git HEAD unavailable", error_code="GIT_HEAD_FAILED")
        commit_sha = validate_commit_sha(head.stdout.strip())
        parent = self._run(["rev-parse", "HEAD^"], cwd=workspace_path)
        if parent.returncode == 0:
            parent_sha = validate_commit_sha(parent.stdout.strip())
        else:
            parent_sha = commit_sha
        message = self._run(["log", "-1", "--format=%B"], cwd=workspace_path)
        files = self._run(["diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"], cwd=workspace_path)
        if files.returncode != 0:
            raise GitOperationError("git diff-tree failed", error_code="GIT_DIFF_FAILED")
        changed = tuple(sorted(line for line in files.stdout.splitlines() if line.strip()))
        return GitCommitSnapshot(
            commit_sha=commit_sha,
            parent_commit_sha=parent_sha,
            message=message.stdout.strip() if message.returncode == 0 else "",
            files_changed=changed,
        )

    def current_head(self, workspace_path: Path) -> str:
        result = self._run(["rev-parse", "HEAD"], cwd=workspace_path)
        if result.returncode != 0:
            raise GitOperationError("git HEAD unavailable", error_code="GIT_HEAD_FAILED")
        return validate_commit_sha(result.stdout.strip())

    def diff_range(
        self,
        workspace_path: Path,
        base_commit_sha: str,
        head_commit_sha: str,
        *,
        max_chars: int,
    ) -> str:
        validate_commit_sha(base_commit_sha)
        validate_commit_sha(head_commit_sha)
        if max_chars <= 0:
            raise GitOperationError("diff max_chars must be positive", error_code="GIT_DIFF_INVALID")
        result = self._run(
            ["--no-pager", "diff", "--no-ext-diff", "--no-color", "--unified=3", base_commit_sha, head_commit_sha],
            cwd=workspace_path,
        )
        if result.returncode != 0:
            raise GitOperationError("git diff failed", error_code="GIT_DIFF_FAILED")
        text = result.stdout
        if len(text) > max_chars:
            suffix = "\n...[diff truncated]"
            return text[: max(0, max_chars - len(suffix))] + suffix
        return text

    def _run(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        credential: GitCredential | None = None,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = self._safe_env(credential)
        command = [
            self._git,
            "-c",
            f"core.hooksPath={self._empty_hooks}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "user.name=SpecFlow",
            "-c",
            "user.email=specflow@local",
            *args,
        ]
        try:
            return subprocess.run(
                command,
                cwd=str(cwd) if cwd is not None else None,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout if timeout is not None else self._timeout,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitOperationError("git command timed out", error_code="GIT_TIMEOUT") from exc
        except OSError as exc:
            raise GitOperationError("git executable unavailable", error_code="GIT_UNAVAILABLE") from exc

    def _safe_env(self, credential: GitCredential | None) -> dict[str, str]:
        names = ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOME")
        env = {name: os.environ[name] for name in names if name in os.environ}
        env.update(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(self._empty_config),
                "LC_ALL": "C",
                "HOME": str(self._empty_hooks.parent),
            }
        )
        if credential is not None:
            secret = base64.b64encode(f"{credential.username}:{credential.password}".encode()).decode("ascii")
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {secret}"
        return env

    def close(self) -> None:
        self._tmp.cleanup()


def build_environment_credential_provider(environ: Mapping[str, str]) -> EnvironmentGitCredentialProvider | None:
    token = environ.get("SPECFLOW_GIT_TOKEN") or environ.get("GIT_TOKEN")
    if not token:
        return None
    username = environ.get("SPECFLOW_GIT_USERNAME") or "x-access-token"
    return EnvironmentGitCredentialProvider(token=token, username=username)
