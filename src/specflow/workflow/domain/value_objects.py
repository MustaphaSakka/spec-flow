from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from .errors import InvalidValueError


class WorkflowState(StrEnum):
    RECEIVED = "RECEIVED"
    ANALYZING = "ANALYZING"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    SPECIFYING = "SPECIFYING"
    AWAITING_SPEC_APPROVAL = "AWAITING_SPEC_APPROVAL"
    ARCHITECTING = "ARCHITECTING"
    PLANNING = "PLANNING"
    AWAITING_PLAN_APPROVAL = "AWAITING_PLAN_APPROVAL"
    IMPLEMENTING = "IMPLEMENTING"
    TESTING = "TESTING"
    REVIEWING = "REVIEWING"
    AWAITING_PR_APPROVAL = "AWAITING_PR_APPROVAL"
    CREATING_PR = "CREATING_PR"
    ESCALATED = "ESCALATED"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class StepState(StrEnum):
    PENDING = "PENDING"
    LEASED = "LEASED"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES: frozenset[WorkflowState] = frozenset(
    {WorkflowState.COMPLETED, WorkflowState.FAILED, WorkflowState.CANCELLED}
)
SUSPENDED_STATES: frozenset[WorkflowState] = frozenset(
    {
        WorkflowState.AWAITING_CLARIFICATION,
        WorkflowState.AWAITING_SPEC_APPROVAL,
        WorkflowState.AWAITING_PLAN_APPROVAL,
        WorkflowState.AWAITING_PR_APPROVAL,
        WorkflowState.ESCALATED,
    }
)

_STEP_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_LEASE_OWNER_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def ensure_aware(value: datetime, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise InvalidValueError(f"{field} must be a timezone-aware datetime")
    return value


@dataclass(frozen=True, slots=True)
class WorkflowRunId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("workflow_run_id must be a UUID")


@dataclass(frozen=True, slots=True)
class WorkflowStepId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("workflow_step_id must be a UUID")


@dataclass(frozen=True, slots=True)
class StepAttemptId:
    value: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.value, UUID):
            raise InvalidValueError("step_attempt_id must be a UUID")


@dataclass(frozen=True, slots=True)
class StepName:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or _STEP_NAME_RE.fullmatch(self.value) is None:
            raise InvalidValueError("step_name must match ^[a-z][a-z0-9_]{0,63}$")


@dataclass(frozen=True, slots=True)
class LeaseOwner:
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or _LEASE_OWNER_RE.fullmatch(self.value) is None:
            raise InvalidValueError("lease_owner must be a safe identifier")


@dataclass(frozen=True, slots=True)
class CycleNumber:
    value: int

    def __post_init__(self) -> None:
        if isinstance(self.value, bool) or not isinstance(self.value, int) or self.value <= 0:
            raise InvalidValueError("cycle must be a positive integer")

    def next(self) -> CycleNumber:
        return CycleNumber(self.value + 1)


@dataclass(frozen=True, slots=True)
class WorkflowLimits:
    max_attempts_per_step: int = 3
    max_steps: int | None = None
    max_duration_seconds: int | None = None

    def __post_init__(self) -> None:
        if self.max_attempts_per_step <= 0:
            raise InvalidValueError("max_attempts_per_step must be positive")
        if self.max_steps is not None and self.max_steps <= 0:
            raise InvalidValueError("max_steps must be positive when set")
        if self.max_duration_seconds is not None and self.max_duration_seconds <= 0:
            raise InvalidValueError("max_duration_seconds must be positive when set")


DEFAULT_ACTIVE_STEP_BY_STATE: dict[WorkflowState, str] = {
    WorkflowState.ANALYZING: "analyze",
    WorkflowState.SPECIFYING: "specify",
    WorkflowState.ARCHITECTING: "architect",
    WorkflowState.PLANNING: "plan",
    WorkflowState.IMPLEMENTING: "implement",
    WorkflowState.TESTING: "test",
    WorkflowState.REVIEWING: "review",
    WorkflowState.CREATING_PR: "create_pr",
}
