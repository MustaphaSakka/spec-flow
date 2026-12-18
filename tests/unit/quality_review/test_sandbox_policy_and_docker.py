from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from specflow.quality_review.adapters.outbound.sandbox.deterministic import (
    DeterministicSandboxAdapter,
    ScriptedSandboxOutcome,
)
from specflow.quality_review.adapters.outbound.sandbox.docker import (
    DockerSandboxAdapter,
    DockerSandboxConfig,
)
from specflow.quality_review.application.contracts import SandboxExecutionRequest
from specflow.quality_review.domain.value_objects import (
    CommandNotAllowedError,
    InvalidCommandPolicyError,
    SandboxExecutionPolicy,
    SandboxRunStatus,
    TestCommandDefinition,
)

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _command(
    command_id: str = "test:pytest",
    *,
    roles: set[str] | None = None,
    read_only: bool = True,
    env: tuple[tuple[str, str], ...] = (),
    success_markers: tuple[str, ...] = ("passed",),
) -> TestCommandDefinition:
    return TestCommandDefinition(
        command_id=command_id,
        program="pytest",
        args=("-q", "--disable-warnings"),
        allowed_roles=frozenset(roles or {"testing"}),
        description="Run test suite",
        timeout_seconds=20.0,
        working_directory=".",
        read_only_workspace=read_only,
        success_markers=success_markers,
        environment=env,
    )


def _request(tmp_path: Path, *, read_only: bool = True) -> SandboxExecutionRequest:
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    return SandboxExecutionRequest(
        execution_id=uuid4(),
        workflow_run_id=uuid4(),
        workspace_id=uuid4(),
        workspace_host_path=workspace,
        workspace_read_only=read_only,
        commit_sha="a" * 40,
        command_id="test:pytest",
        program="pytest",
        args=("-q",),
        working_directory="subdir",
        timeout_seconds=20.0,
        environment=(("PYTHONHASHSEED", "0"),),
        network_enabled=True,
    )


def test_policy_rejects_secret_env_non_readonly_testing_and_unauthorized_roles() -> None:
    with pytest.raises(InvalidCommandPolicyError):
        _command(env=(("SPECFLOW_LLM_API_KEY", "secret"),))
    with pytest.raises(InvalidCommandPolicyError):
        _command(roles={"testing"}, read_only=False)
    with pytest.raises(InvalidCommandPolicyError):
        _command(roles={"testing"}).__class__(
            command_id="bad id",
            program="pytest",
            args=(),
            allowed_roles=frozenset({"testing"}),
        )
    with pytest.raises(InvalidCommandPolicyError):
        TestCommandDefinition(
            command_id="test:bad-role",
            program="pytest",
            args=(),
            allowed_roles=frozenset({"review"}),
        )
    with pytest.raises(InvalidCommandPolicyError):
        TestCommandDefinition(
            command_id="test:bad-workdir",
            program="pytest",
            args=(),
            allowed_roles=frozenset({"testing"}),
            working_directory="../outside",
        )
    with pytest.raises(InvalidCommandPolicyError):
        SandboxExecutionPolicy(commands=(_command(), _command()))
    policy = SandboxExecutionPolicy(commands=(_command(), _command("code:lint", roles={"coding"}, success_markers=())))
    assert policy.network_enabled is False
    assert policy.command_for("test:pytest", role="testing").command_id == "test:pytest"
    with pytest.raises(CommandNotAllowedError):
        policy.command_for("code:lint", role="testing")
    with pytest.raises(CommandNotAllowedError):
        policy.command_for("unknown", role="testing")


def test_docker_sandbox_command_is_hardened_without_secrets_or_extra_mounts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: list[tuple[list[str], dict[str, str]]] = []
    removed: list[list[str]] = []

    class _Process:
        returncode = 0

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            del timeout
            return "2 passed in 0.01s", ""

        def kill(self) -> None:
            pass

    def fake_popen(command: list[str], **kwargs: object) -> _Process:
        captured.append((command, dict(kwargs["env"])))  # type: ignore[arg-type]
        return _Process()

    def fake_run(command: list[str], **kwargs: object) -> object:
        del kwargs
        removed.append(command)
        return object()

    monkeypatch.setattr("subprocess.Popen", fake_popen)
    monkeypatch.setattr("subprocess.run", fake_run)
    secret = "super-secret-host-token"
    config = DockerSandboxConfig(
        image="python:3.13-slim",
        cpus=0.5,
        memory_mb=256,
        pids_limit=64,
        tmpfs_mb=16,
    )
    adapter = DockerSandboxAdapter(config, environ={"PATH": "path", "HOST_SECRET": secret})
    result = adapter.execute(_request(tmp_path))
    assert result.status is SandboxRunStatus.SUCCEEDED
    assert result.exit_code == 0
    assert "2 passed" in result.stdout
    assert captured
    command, env = captured[0]
    assert command[command.index("--network") + 1] == "bridge"
    assert "--read-only" in command
    assert command[command.index("--user") + 1] == "65534:65534"
    assert command[command.index("--cap-drop") + 1] == "ALL"
    assert command[command.index("--security-opt") + 1] == "no-new-privileges"
    assert command[command.index("--pids-limit") + 1] == "64"
    assert command[command.index("--memory") + 1] == "256m"
    assert command[command.index("--cpus") + 1] == "0.5"
    assert any(item.startswith("/tmp:rw,nosuid,size=16m") for item in command)
    mounts = [command[index + 1] for index, item in enumerate(command) if item == "--mount"]
    assert len(mounts) == 1 and mounts[0].endswith(",readonly") and "/workspace" in mounts[0]
    assert all("docker.sock" not in item for item in command)
    assert "--env" in command
    assert not any(secret in value for value in command)
    assert not any(secret in value for value in env.values())
    assert any(item.startswith("PYTHONHASHSEED=") for item in command)
    assert command[-2:] == ["pytest", "-q"]
    assert removed and removed[0][:3] == ["docker", "rm", "-f"]


def test_docker_sandbox_maps_engine_error_and_timeout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class _EngineErrorProcess:
        returncode = 125

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            del timeout
            return "", "Cannot connect to the Docker daemon"

        def kill(self) -> None:
            pass

    monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: _EngineErrorProcess())
    monkeypatch.setattr("subprocess.run", lambda *args, **kwargs: object())
    adapter = DockerSandboxAdapter(DockerSandboxConfig(image="python:3.13-slim"))
    engine_error = adapter.execute(_request(tmp_path))
    assert engine_error.status is SandboxRunStatus.ERROR
    assert engine_error.error_code == "SANDBOX_ENGINE_ERROR"

    class _TimeoutProcess:
        returncode = None

        def __init__(self) -> None:
            self.calls = 0

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            self.calls += 1
            if self.calls == 1:
                import subprocess

                raise subprocess.TimeoutExpired(cmd="docker", timeout=timeout or 1)
            return "", ""

        def kill(self) -> None:
            pass

    monkeypatch.setattr("subprocess.Popen", lambda *args, **kwargs: _TimeoutProcess())
    timeout = adapter.execute(_request(tmp_path))
    assert timeout.status is SandboxRunStatus.TIMED_OUT
    assert timeout.timed_out is True and timeout.error_code == "SANDBOX_TIMEOUT"


def test_docker_config_requires_image_and_positive_limits() -> None:
    with pytest.raises(ValueError):
        DockerSandboxConfig(image="")
    with pytest.raises(ValueError):
        DockerSandboxConfig(image="python:3.13-slim", memory_mb=0)
    with pytest.raises(ValueError):
        DockerSandboxConfig(image="python:3.13-slim", cpus=0)


def test_deterministic_sandbox_returns_scripted_sequence_and_explicit_missing_error(tmp_path: Path) -> None:
    adapter = DeterministicSandboxAdapter(
        outcomes={
            "test:pytest": (
                ScriptedSandboxOutcome(SandboxRunStatus.FAILED, 1, "1 failed", ""),
                ScriptedSandboxOutcome(SandboxRunStatus.SUCCEEDED, 0, "2 passed", ""),
            )
        }
    )
    first = adapter.execute(_request(tmp_path))
    second = adapter.execute(_request(tmp_path))
    third = adapter.execute(_request(tmp_path))
    assert first.status is SandboxRunStatus.FAILED
    assert second.status is SandboxRunStatus.SUCCEEDED
    assert third.status is SandboxRunStatus.SUCCEEDED
    missing = DeterministicSandboxAdapter()
    result = missing.execute(_request(tmp_path))
    assert result.status is SandboxRunStatus.ERROR and result.error_code == "NO_SCRIPTED_SANDBOX_OUTCOME"
