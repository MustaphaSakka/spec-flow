from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _StrictContent(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PrdContent(_StrictContent):
    problem: str = Field(min_length=1, max_length=16384)
    goals: list[str] = Field(min_length=1, max_length=50)
    nonGoals: list[str] = Field(max_length=50)
    actors: list[str] = Field(max_length=50)
    useCases: list[str] = Field(max_length=100)
    constraints: list[str] = Field(max_length=100)
    assumptions: list[str] = Field(max_length=100)
    openQuestions: list[str] = Field(max_length=100)
    scopeReference: str = Field(min_length=1, max_length=255)


class AcceptanceCriterionContent(_StrictContent):
    id: str = Field(pattern=r"^AC-[A-Z0-9-]+$", max_length=64)
    given: str = Field(min_length=1, max_length=16384)
    when: str = Field(min_length=1, max_length=16384)
    then: str = Field(min_length=1, max_length=16384)


class RequirementContent(_StrictContent):
    id: str = Field(pattern=r"^REQ-[A-Z0-9-]+$", max_length=64)
    statement: str = Field(min_length=1, max_length=16384)
    acceptanceCriteria: list[AcceptanceCriterionContent] = Field(min_length=1, max_length=50)


class FunctionalSpecificationContent(_StrictContent):
    requirements: list[RequirementContent] = Field(min_length=1, max_length=300)
    edgeCases: list[str] = Field(max_length=100)
    outOfScope: list[str] = Field(max_length=100)
    questions: list[str] = Field(max_length=100)
    sources: list[str] = Field(max_length=100)


class InterfaceContent(_StrictContent):
    name: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1, max_length=16384)


class TechnicalSpecificationContent(_StrictContent):
    designOverview: str = Field(min_length=1, max_length=16384)
    interfaces: list[InterfaceContent] = Field(max_length=100)
    dataModel: str = Field(min_length=1, max_length=16384)
    constraints: list[str] = Field(max_length=100)
    testStrategy: str = Field(min_length=1, max_length=16384)
    securityConsiderations: str = Field(min_length=1, max_length=16384)
    knownRisks: list[str] = Field(max_length=100)
    references: list[str] = Field(max_length=100)


class ArchitectureDecisionContent(_StrictContent):
    id: str = Field(pattern=r"^DECISION-[A-Z0-9-]+$", max_length=64)
    title: str = Field(min_length=1, max_length=255)
    context: str = Field(min_length=1, max_length=16384)
    decision: str = Field(min_length=1, max_length=16384)
    alternatives: list[str] = Field(min_length=1, max_length=50)
    consequences: str = Field(min_length=1, max_length=16384)


class ArchitectureDocumentContent(_StrictContent):
    context: str = Field(min_length=1, max_length=16384)
    decisions: list[ArchitectureDecisionContent] = Field(min_length=1, max_length=100)
    componentImpacts: list[str] = Field(max_length=100)
    risks: list[str] = Field(max_length=100)
    references: list[str] = Field(max_length=100)


class RequirementCoverageContent(_StrictContent):
    requirement: str = Field(pattern=r"^REQ-[A-Z0-9-]+$")
    tasks: list[str] = Field(max_length=200)


class ImplementationPlanContent(_StrictContent):
    summary: str = Field(min_length=1, max_length=16384)
    steps: list[str] = Field(min_length=1, max_length=200)
    ordering: list[str] = Field(max_length=200)
    verificationStrategy: str = Field(min_length=1, max_length=16384)
    risks: list[str] = Field(max_length=100)
    rollback: str | None = Field(default=None, min_length=1, max_length=16384)
    requirementCoverage: list[RequirementCoverageContent] = Field(max_length=300)
    references: list[str] = Field(max_length=100)


class TaskContent(_StrictContent):
    taskKey: str = Field(pattern=r"^TASK-[A-Z0-9-]+$", max_length=64)
    title: str = Field(min_length=1, max_length=255)
    description: str = Field(min_length=1, max_length=16384)
    kind: Literal["feature", "fix", "test", "chore", "docs"]
    dependsOn: list[str] = Field(max_length=100)
    verificationCriteria: list[str] = Field(min_length=1, max_length=50)
    expectedTouches: list[str] = Field(max_length=100)
    requirementRefs: list[str] = Field(max_length=100)
    choreJustification: str | None = Field(default=None, min_length=1, max_length=16384)


class ValidationReportContent(_StrictContent):
    targetRef: dict[str, object]
    outcome: Literal["PASSED", "FAILED", "NEEDS_REVIEW"]
    engineVersion: str = Field(min_length=1, max_length=255)
    summary: str = Field(min_length=1, max_length=16384)


CONTENT_MODELS: dict[str, type[_StrictContent]] = {
    "PRD": PrdContent,
    "FUNCTIONAL_SPECIFICATION": FunctionalSpecificationContent,
    "TECHNICAL_SPECIFICATION": TechnicalSpecificationContent,
    "ARCHITECTURE_DOCUMENT": ArchitectureDocumentContent,
    "IMPLEMENTATION_PLAN": ImplementationPlanContent,
    "TASK": TaskContent,
    "VALIDATION_REPORT": ValidationReportContent,
}
