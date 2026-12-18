from __future__ import annotations

from .errors import InvalidTransitionError
from .value_objects import TERMINAL_STATES, WorkflowState

ALLOWED_TRANSITIONS: dict[WorkflowState, frozenset[WorkflowState]] = {
    WorkflowState.RECEIVED: frozenset({WorkflowState.ANALYZING, WorkflowState.CANCELLED}),
    WorkflowState.ANALYZING: frozenset(
        {
            WorkflowState.SPECIFYING,
            WorkflowState.AWAITING_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.AWAITING_CLARIFICATION: frozenset(
        {
            WorkflowState.ANALYZING,
            WorkflowState.SPECIFYING,
            WorkflowState.ARCHITECTING,
            WorkflowState.PLANNING,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.SPECIFYING: frozenset(
        {
            WorkflowState.AWAITING_SPEC_APPROVAL,
            WorkflowState.ARCHITECTING,
            WorkflowState.AWAITING_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.AWAITING_SPEC_APPROVAL: frozenset(
        {
            WorkflowState.ARCHITECTING,
            WorkflowState.SPECIFYING,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.ARCHITECTING: frozenset(
        {
            WorkflowState.PLANNING,
            WorkflowState.AWAITING_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.PLANNING: frozenset(
        {
            WorkflowState.AWAITING_PLAN_APPROVAL,
            WorkflowState.IMPLEMENTING,
            WorkflowState.AWAITING_CLARIFICATION,
            WorkflowState.FAILED,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.AWAITING_PLAN_APPROVAL: frozenset(
        {
            WorkflowState.IMPLEMENTING,
            WorkflowState.PLANNING,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.IMPLEMENTING: frozenset(
        {
            WorkflowState.TESTING,
            WorkflowState.FAILED,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.TESTING: frozenset(
        {
            WorkflowState.REVIEWING,
            WorkflowState.IMPLEMENTING,
            WorkflowState.ESCALATED,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.REVIEWING: frozenset(
        {
            WorkflowState.AWAITING_PR_APPROVAL,
            WorkflowState.CREATING_PR,
            WorkflowState.IMPLEMENTING,
            WorkflowState.ESCALATED,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.AWAITING_PR_APPROVAL: frozenset(
        {
            WorkflowState.CREATING_PR,
            WorkflowState.IMPLEMENTING,
            WorkflowState.PLANNING,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.CREATING_PR: frozenset(
        {
            WorkflowState.COMPLETED,
            WorkflowState.IMPLEMENTING,
            WorkflowState.FAILED,
            WorkflowState.ESCALATED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.ESCALATED: frozenset(
        {
            WorkflowState.PLANNING,
            WorkflowState.IMPLEMENTING,
            WorkflowState.FAILED,
            WorkflowState.CANCELLED,
        }
    ),
    WorkflowState.COMPLETED: frozenset(),
    WorkflowState.FAILED: frozenset(),
    WorkflowState.CANCELLED: frozenset(),
}


def is_terminal(state: WorkflowState) -> bool:
    return state in TERMINAL_STATES


def ensure_transition_allowed(from_state: WorkflowState, to_state: WorkflowState) -> None:
    if to_state not in ALLOWED_TRANSITIONS[from_state]:
        raise InvalidTransitionError(f"transition {from_state.value} -> {to_state.value} is not allowed")
