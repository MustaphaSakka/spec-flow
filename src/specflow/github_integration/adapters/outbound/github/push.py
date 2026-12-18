from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path

from ....application.outbound import InstallationToken
from ....domain.errors import GitHubBranchError, GitHubOutboundConfigurationError
from ....domain.outbound import validate_commit_sha, validate_outbound_branch


class CliGitBranchPublisher:
    """Pousse une branche via `git push` sans shell, sans force et sans secret en argument."""

    def __init__(
        self,
        *,
        git_binary: str = "git",
        timeout_seconds: float = 60.0,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self._git = git_binary
        self._timeout = timeout_seconds
        self._environ = os.environ if environ is None else environ
        temp = tempfile.TemporaryDirectory(prefix="specflow-git-push-")
        self._temp = temp
        root = Path(temp.name)
        self._empty_config = root / "gitconfig"
        self._empty_config.write_text("", encoding="utf-8")
        self._empty_hooks = root / "hooks"
        self._empty_hooks.mkdir()

    def __repr__(self) -> str:
        return "CliGitBranchPublisher()"

    def push(
        self,
        *,
        workspace_path: Path,
        remote_url: str,
        branch: str,
        commit_sha: str,
        token: InstallationToken,
    ) -> None:
        validate_outbound_branch(branch)
        validate_commit_sha(commit_sha)
        if (
            not isinstance(remote_url, str)
            or not remote_url
            or len(remote_url) > 1000
            or any(ord(ch) < 32 for ch in remote_url)
            or remote_url.startswith("-")
        ):
            raise GitHubOutboundConfigurationError("invalid push remote URL", error_code="GITHUB_PUSH_REMOTE_INVALID")
        if not remote_url.startswith(("https://", "http://")) and not Path(remote_url).is_absolute():
            raise GitHubOutboundConfigurationError(
                "push remote must be HTTPS or an absolute local bare repository path",
                error_code="GITHUB_PUSH_REMOTE_INVALID",
            )
        if not workspace_path.is_dir() or workspace_path.is_symlink():
            raise GitHubBranchError("workspace path is missing", error_code="GITHUB_WORKSPACE_MISSING")
        env = self._safe_env(remote_url, token)
        command = [
            self._git,
            "-c",
            f"core.hooksPath={self._empty_hooks}",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "push.default=nothing",
            "-C",
            str(workspace_path),
            "push",
            "--porcelain",
            remote_url,
            f"{commit_sha}:refs/heads/{branch}",
        ]
        try:
            completed = subprocess.run(
                command,
                env=env,
                capture_output=True,
                text=True,
                timeout=self._timeout,
                check=False,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise GitHubBranchError("git push timed out", error_code="GITHUB_PUSH_TIMEOUT") from exc
        except OSError as exc:
            raise GitHubBranchError("git executable unavailable", error_code="GITHUB_UNAVAILABLE") from exc
        if completed.returncode != 0:
            raise GitHubBranchError("git push rejected", error_code="GITHUB_PUSH_FAILED")

    def _safe_env(self, remote_url: str, token: InstallationToken) -> dict[str, str]:
        allowed = ("PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "HOME")
        env = {name: self._environ[name] for name in allowed if name in self._environ}
        env.update(
            {
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(self._empty_config),
                "LC_ALL": "C",
                "HOME": str(self._empty_hooks.parent),
            }
        )
        if remote_url.startswith(("https://", "http://")):
            secret = base64.b64encode(f"x-access-token:{token.token}".encode()).decode("ascii")
            env["GIT_CONFIG_COUNT"] = "1"
            env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
            env["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {secret}"
        return env

    def close(self) -> None:
        self._temp.cleanup()


__all__ = ["CliGitBranchPublisher"]
