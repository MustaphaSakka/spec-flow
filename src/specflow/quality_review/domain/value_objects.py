from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

_COMMAND_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,63}$")
_PROGRAM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
_SECRET_ENV_RE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)


class QualityReviewError(Exception):
    """Erreur de base du bounded context Quality & Review."""


class InvalidCommandPolicyError(QualityReviewError):
    """Politique de commandes invalide."""


class CommandNotAllowedError(QualityReviewError):
    """Commande inconnue ou non autorisée pour le rôle demandé."""


class TestRunNotFoundError(QualityReviewError):
    """Exécution de test introuvable."""


class SandboxError(QualityReviewError):
    """Erreur d'infrastructure de sandbox."""


class TestOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    ERROR = "ERROR"


class SandboxRunStatus(StrEnum):
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    RESOURCE_LIMITED = "RESOURCE_LIMITED"
    BLOCKED = "BLOCKED"
    ERROR = "ERROR"


ALLOWED_EXECUTION_ROLES = frozenset({"testing", "coding"})


@dataclass(frozen=True, slots=True)
class TestCommandDefinition:
    command_id: str
    program: str
    args: tuple[str, ...]
    allowed_roles: frozenset[str]
    description: str = ""
    timeout_seconds: float = 60.0
    working_directory: str = "."
    read_only_workspace: bool = True
    success_markers: tuple[str, ...] = ()
    environment_error_markers: tuple[str, ...] = ()
    environment: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not _COMMAND_ID_RE.match(self.command_id):
            raise InvalidCommandPolicyError("invalid command_id")
        if not _PROGRAM_RE.match(self.program):
            raise InvalidCommandPolicyError("program must be a simple executable name")
        if len(self.args) > 100 or any(
            not isinstance(arg, str) or "\x00" in arg or "\n" in arg or len(arg) > 1000 for arg in self.args
        ):
            raise InvalidCommandPolicyError("invalid command arguments")
        if not self.allowed_roles or not self.allowed_roles.issubset(ALLOWED_EXECUTION_ROLES):
            raise InvalidCommandPolicyError("allowed_roles must be a subset of testing/coding")
        if self.timeout_seconds <= 0 or self.timeout_seconds > 3600:
            raise InvalidCommandPolicyError("timeout_seconds out of range")
        if (
            not self.working_directory
            or self.working_directory.startswith("/")
            or "\\" in self.working_directory
            or ".." in self.working_directory.split("/")
        ):
            raise InvalidCommandPolicyError("working_directory must be relative inside workspace")
        if "testing" in self.allowed_roles and not self.read_only_workspace:
            raise InvalidCommandPolicyError("testing commands must use a read-only workspace")
        if any(not marker or len(marker) > 200 for marker in self.success_markers + self.environment_error_markers):
            raise InvalidCommandPolicyError("invalid result marker")
        for name, value in self.environment:
            if not _ENV_NAME_RE.match(name):
                raise InvalidCommandPolicyError(f"invalid environment variable name: {name!r}")
            if _SECRET_ENV_RE.search(name):
                raise InvalidCommandPolicyError("secret-like environment variables are forbidden in sandbox commands")
            if "\x00" in value or "\n" in value or len(value) > 512:
                raise InvalidCommandPolicyError(f"invalid environment value for {name}")
        if len(self.environment) > 20:
            raise InvalidCommandPolicyError("too many environment variables")

    @property
    def command_display(self) -> tuple[str, ...]:
        return (self.program, *self.args)


@dataclass(frozen=True, slots=True)
class SandboxExecutionPolicy:
    commands: tuple[TestCommandDefinition, ...]
    network_enabled: bool = False
    policy_version: str = "mvp4-sandbox@v1"

    def __post_init__(self) -> None:
        if not self.policy_version.strip():
            raise InvalidCommandPolicyError("policy_version is required")
        ids = [command.command_id for command in self.commands]
        if len(ids) != len(set(ids)):
            raise InvalidCommandPolicyError("command ids must be unique")

    def command_for(self, command_id: str, *, role: str) -> TestCommandDefinition:
        for command in self.commands:
            if command.command_id == command_id:
                if role not in command.allowed_roles:
                    raise CommandNotAllowedError(f"command {command_id!r} is not allowed for role {role!r}")
                return command
        raise CommandNotAllowedError(f"unknown command {command_id!r}")

    def commands_for_role(self, role: str) -> tuple[TestCommandDefinition, ...]:
        return tuple(command for command in self.commands if role in command.allowed_roles)
