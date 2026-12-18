from __future__ import annotations

import os
import subprocess
import time
from dataclasses import dataclass

from .....shared.tracing import NoOpTracer, TechnicalTracer, span_attributes
from ....application.contracts import SandboxExecutionRequest, SandboxExecutionResult
from ....application.ports import SandboxPort
from ....domain.value_objects import SandboxRunStatus


@dataclass(frozen=True, slots=True)
class DockerSandboxConfig:
    image: str
    docker_binary: str = "docker"
    cpus: float = 1.0
    memory_mb: int = 512
    pids_limit: int = 128
    tmpfs_mb: int = 64
    timeout_grace_seconds: float = 5.0
    max_output_chars: int = 200_000

    def __post_init__(self) -> None:
        if not self.image.strip() or any(char.isspace() for char in self.image):
            raise ValueError("sandbox image is required and must not contain whitespace")
        if not self.docker_binary.strip():
            raise ValueError("docker_binary is required")
        if self.cpus <= 0 or self.memory_mb <= 0 or self.pids_limit <= 0 or self.tmpfs_mb <= 0:
            raise ValueError("sandbox resource limits must be positive")
        if self.timeout_grace_seconds <= 0 or self.max_output_chars <= 0:
            raise ValueError("sandbox timeout/output limits must be positive")


class DockerSandboxAdapter(SandboxPort):
    """Prototype MVP-4 : conteneur éphémère durci (non-root, réseau désactivé, rootfs read-only, limites).

    Limite assumée : isolation par conteneur standard, pas gVisor/microVM ; quota disque du bind mount
    read-only non appliqué par le noyau, les écritures conteneur sont bornées au tmpfs /tmp.
    """

    def __init__(
        self,
        config: DockerSandboxConfig,
        *,
        tracer: TechnicalTracer | None = None,
        environ: dict[str, str] | None = None,
    ) -> None:
        self._config = config
        self._tracer = tracer if tracer is not None else NoOpTracer()
        self._environ = dict(os.environ if environ is None else environ)

    @property
    def config(self) -> DockerSandboxConfig:
        return self._config

    def execute(self, request: SandboxExecutionRequest) -> SandboxExecutionResult:
        started = time.perf_counter()
        with self._tracer.start_span(
            "sandbox.execute",
            span_attributes(
                execution_id=str(request.execution_id),
                workflow_run_id=str(request.workflow_run_id),
                workspace_id=str(request.workspace_id),
                commit_sha=request.commit_sha,
                command_id=request.command_id,
                image=self._config.image,
                workspace_read_only=request.workspace_read_only,
            ),
        ) as span:
            validation_error = self._validate_request(request)
            if validation_error is not None:
                elapsed = int((time.perf_counter() - started) * 1000)
                span.set_attribute("status", SandboxRunStatus.BLOCKED.value)
                span.set_attribute("error_code", validation_error)
                return SandboxExecutionResult(
                    execution_id=request.execution_id,
                    status=SandboxRunStatus.BLOCKED,
                    duration_ms=elapsed,
                    error_code=validation_error,
                )
            container_name = f"specflow-sandbox-{request.execution_id.hex[:32]}"
            command = self._docker_command(request, container_name)
            stdout = ""
            stderr = ""
            timed_out = False
            exit_code: int | None = None
            status = SandboxRunStatus.ERROR
            error_code: str | None = None
            process: subprocess.Popen[str] | None = None
            try:
                process = subprocess.Popen(
                    command,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=self._docker_cli_env(),
                    shell=False,
                )
                try:
                    stdout, stderr = process.communicate(timeout=request.timeout_seconds)
                    exit_code = process.returncode
                except subprocess.TimeoutExpired:
                    timed_out = True
                    self._remove_container(container_name)
                    process.kill()
                    stdout, stderr = process.communicate(timeout=self._config.timeout_grace_seconds)
                    status = SandboxRunStatus.TIMED_OUT
                    error_code = "SANDBOX_TIMEOUT"
                if not timed_out:
                    if exit_code == 0:
                        status = SandboxRunStatus.SUCCEEDED
                    elif exit_code == 125:
                        status = SandboxRunStatus.ERROR
                        error_code = "SANDBOX_ENGINE_ERROR"
                    elif exit_code == 137:
                        status = SandboxRunStatus.RESOURCE_LIMITED
                        error_code = "SANDBOX_RESOURCE_LIMIT"
                    else:
                        status = SandboxRunStatus.FAILED
            except OSError as exc:
                status = SandboxRunStatus.ERROR
                error_code = "SANDBOX_UNAVAILABLE"
                stderr = f"sandbox runtime unavailable: {type(exc).__name__}"
                del exc
            finally:
                self._remove_container(container_name)
            elapsed = int((time.perf_counter() - started) * 1000)
            output_truncated = (
                len(stdout) > self._config.max_output_chars or len(stderr) > self._config.max_output_chars
            )
            stdout = stdout[: self._config.max_output_chars]
            stderr = stderr[: self._config.max_output_chars]
            if exit_code is not None:
                span.set_attribute("exit_code", exit_code)
            span.set_attribute("status", status.value)
            span.set_attribute("duration_ms", elapsed)
            span.set_attribute("timed_out", timed_out)
            span.set_attribute("resource_limited", status is SandboxRunStatus.RESOURCE_LIMITED)
            if error_code:
                span.set_attribute("error_code", error_code)
            return SandboxExecutionResult(
                execution_id=request.execution_id,
                status=status,
                exit_code=exit_code,
                stdout=stdout,
                stderr=stderr,
                duration_ms=elapsed,
                timed_out=timed_out,
                resource_limited=status is SandboxRunStatus.RESOURCE_LIMITED,
                output_truncated=output_truncated,
                error_code=error_code,
            )

    def _validate_request(self, request: SandboxExecutionRequest) -> str | None:
        if (
            not request.working_directory
            or request.working_directory.startswith("/")
            or "\\" in request.working_directory
            or ".." in request.working_directory.split("/")
        ):
            return "INVALID_WORKING_DIRECTORY"
        if not request.workspace_host_path.is_dir() or request.workspace_host_path.is_symlink():
            return "WORKSPACE_UNAVAILABLE"
        if any("\x00" in value for value in (request.program, *request.args)):
            return "INVALID_COMMAND"
        return None

    def _docker_command(self, request: SandboxExecutionRequest, container_name: str) -> list[str]:
        workdir = "/workspace"
        if request.working_directory not in ("", "."):
            workdir = f"/workspace/{request.working_directory}"
        mount = f"type=bind,source={request.workspace_host_path},target=/workspace"
        if request.workspace_read_only:
            mount += ",readonly"
        command = [
            self._config.docker_binary,
            "run",
            "--rm",
            "--init",
            "--name",
            container_name,
            "--network",
            "bridge" if request.network_enabled else "none",
            "--read-only",
            "--user",
            "65534:65534",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            str(self._config.pids_limit),
            "--memory",
            f"{self._config.memory_mb}m",
            "--memory-swap",
            f"{self._config.memory_mb}m",
            "--cpus",
            str(self._config.cpus),
            "--tmpfs",
            f"/tmp:rw,nosuid,size={self._config.tmpfs_mb}m",
            "--mount",
            mount,
            "--workdir",
            workdir,
            "--env",
            "HOME=/tmp",
            "--env",
            "PYTHONDONTWRITEBYTECODE=1",
        ]
        for name, value in request.environment:
            command.extend(["--env", f"{name}={value}"])
        command.extend([self._config.image, request.program, *request.args])
        return command

    def _docker_cli_env(self) -> dict[str, str]:
        names = (
            "PATH",
            "SYSTEMROOT",
            "COMSPEC",
            "PATHEXT",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "HOME",
            "DOCKER_HOST",
            "DOCKER_CONTEXT",
            "DOCKER_CONFIG",
        )
        return {name: self._environ[name] for name in names if name in self._environ}

    def _remove_container(self, container_name: str) -> None:
        try:
            subprocess.run(
                [self._config.docker_binary, "rm", "-f", container_name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self._docker_cli_env(),
                timeout=self._config.timeout_grace_seconds,
                check=False,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError):
            pass
