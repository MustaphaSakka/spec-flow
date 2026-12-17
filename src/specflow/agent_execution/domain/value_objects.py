from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class AgentName(StrEnum):
    PRODUCT = "product"
    SPECIFICATION = "specification"
    ARCHITECTURE = "architecture"
    PLANNING = "planning"
    CODING = "coding"
    TESTING = "testing"
    REVIEW = "review"
    PR = "pr"


class AgentStatus(StrEnum):
    OK = "OK"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    REFUSED = "REFUSED"
    FAILED = "FAILED"


class AgentArtifactType(StrEnum):
    PRD = "PRD"
    FUNCTIONAL_SPECIFICATION = "FUNCTIONAL_SPECIFICATION"
    TECHNICAL_SPECIFICATION = "TECHNICAL_SPECIFICATION"
    ARCHITECTURE_DOCUMENT = "ARCHITECTURE_DOCUMENT"
    IMPLEMENTATION_PLAN = "IMPLEMENTATION_PLAN"
    TASK = "TASK"
    VALIDATION_REPORT = "VALIDATION_REPORT"


class AgentExternalReferenceKind(StrEnum):
    CODE_CHANGE = "CODE_CHANGE"
    TEST = "TEST"
    EVIDENCE = "EVIDENCE"


AGENT_ROLE_BY_NAME: dict[AgentName, str] = {
    AgentName.PRODUCT: "product_agent",
    AgentName.SPECIFICATION: "specification_agent",
    AgentName.ARCHITECTURE: "architecture_agent",
    AgentName.PLANNING: "planning_agent",
    AgentName.CODING: "coding_agent",
    AgentName.TESTING: "testing_agent",
    AgentName.REVIEW: "review_agent",
    AgentName.PR: "pr_agent",
}

ALLOWED_TOOLS_BY_AGENT: dict[AgentName, frozenset[str]] = {
    AgentName.PRODUCT: frozenset({"artifact.read", "repo.read"}),
    AgentName.SPECIFICATION: frozenset({"artifact.read", "repo.read"}),
    AgentName.ARCHITECTURE: frozenset({"artifact.read", "repo.read"}),
    AgentName.PLANNING: frozenset({"artifact.read", "repo.read"}),
    AgentName.CODING: frozenset({"artifact.read", "repo.read", "repo.write", "repo.commit", "sandbox.exec"}),
    AgentName.TESTING: frozenset({"artifact.read", "repo.read", "sandbox.exec"}),
    AgentName.REVIEW: frozenset({"artifact.read", "repo.read"}),
    AgentName.PR: frozenset({"artifact.read", "github.pr.create"}),
}


@dataclass(frozen=True, slots=True)
class InvocationKey:
    """Clé d'idempotence stable d'une exécution d'étape d'agent."""

    workflow_run_id: UUID
    step_name: str
    attempt: int

    def __post_init__(self) -> None:
        if not isinstance(self.workflow_run_id, UUID):
            raise ValueError("workflow_run_id must be a UUID")
        if not self.step_name:
            raise ValueError("step_name must be non-empty")
        if self.attempt < 1:
            raise ValueError("attempt must be positive")

    def as_string(self) -> str:
        return f"{self.workflow_run_id}:{self.step_name}:{self.attempt}"
