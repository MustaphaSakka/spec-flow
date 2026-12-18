from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

Text = Annotated[str, StringConstraints(min_length=1, max_length=16384)]
ShortText = Annotated[str, StringConstraints(min_length=1, max_length=255)]
SummaryText = Annotated[str, StringConstraints(min_length=1, max_length=2000)]
QuestionText = Annotated[str, StringConstraints(min_length=1, max_length=1000)]


class OutputStatus(StrEnum):
    OK = "OK"
    NEEDS_CLARIFICATION = "NEEDS_CLARIFICATION"
    REFUSED = "REFUSED"


class OutputConfidence(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class _CognitiveModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _AgentOutputBase(_CognitiveModel):
    status: OutputStatus
    summary: SummaryText
    questions: list[QuestionText] = Field(default_factory=list, max_length=50)
    confidence: OutputConfidence = OutputConfidence.HIGH

    @model_validator(mode="after")
    def _validate_questions(self) -> _AgentOutputBase:
        if self.status is OutputStatus.NEEDS_CLARIFICATION and not self.questions:
            raise ValueError("NEEDS_CLARIFICATION requires at least one question")
        return self


class ProductPrdContent(_CognitiveModel):
    problem: Text
    goals: list[Text] = Field(min_length=1, max_length=50)
    nonGoals: list[Text] = Field(default_factory=list, max_length=50)
    actors: list[Text] = Field(default_factory=list, max_length=50)
    useCases: list[Text] = Field(default_factory=list, max_length=100)
    constraints: list[Text] = Field(default_factory=list, max_length=100)
    assumptions: list[Text] = Field(default_factory=list, max_length=100)
    openQuestions: list[Text] = Field(default_factory=list, max_length=100)
    scopeReference: ShortText


class AcceptanceCriterionContent(_CognitiveModel):
    id: Annotated[str, StringConstraints(pattern=r"^AC-[A-Z0-9-]+$", max_length=64)]
    given: Text
    when: Text
    then: Text


class RequirementContent(_CognitiveModel):
    id: Annotated[str, StringConstraints(pattern=r"^REQ-[A-Z0-9-]+$", max_length=64)]
    statement: Text
    acceptanceCriteria: list[AcceptanceCriterionContent] = Field(min_length=1, max_length=50)


class FunctionalSpecificationContent(_CognitiveModel):
    requirements: list[RequirementContent] = Field(min_length=1, max_length=300)
    edgeCases: list[Text] = Field(default_factory=list, max_length=100)
    outOfScope: list[Text] = Field(default_factory=list, max_length=100)
    questions: list[Text] = Field(default_factory=list, max_length=100)
    sources: list[Text] = Field(default_factory=list, max_length=100)


class ArchitectureDecisionContent(_CognitiveModel):
    id: Annotated[str, StringConstraints(pattern=r"^DECISION-[A-Z0-9-]+$", max_length=64)]
    title: ShortText
    context: Text
    decision: Text
    alternatives: list[Text] = Field(min_length=1, max_length=50)
    consequences: Text


class ArchitectureDocumentContent(_CognitiveModel):
    context: Text
    decisions: list[ArchitectureDecisionContent] = Field(min_length=1, max_length=100)
    componentImpacts: list[Text] = Field(default_factory=list, max_length=100)
    risks: list[Text] = Field(default_factory=list, max_length=100)
    references: list[Text] = Field(default_factory=list, max_length=100)


class InterfaceContent(_CognitiveModel):
    name: ShortText
    description: Text


class TechnicalSpecificationContent(_CognitiveModel):
    designOverview: Text
    interfaces: list[InterfaceContent] = Field(default_factory=list, max_length=100)
    dataModel: Text
    constraints: list[Text] = Field(default_factory=list, max_length=100)
    testStrategy: Text
    securityConsiderations: Text
    knownRisks: list[Text] = Field(default_factory=list, max_length=100)
    references: list[Text] = Field(default_factory=list, max_length=100)


class RequirementCoverageContent(_CognitiveModel):
    requirement: Annotated[str, StringConstraints(pattern=r"^REQ-[A-Z0-9-]+$")]
    tasks: list[Text] = Field(default_factory=list, max_length=200)


class ImplementationPlanContent(_CognitiveModel):
    summary: Text
    steps: list[Text] = Field(min_length=1, max_length=200)
    ordering: list[Text] = Field(default_factory=list, max_length=200)
    verificationStrategy: Text
    risks: list[Text] = Field(default_factory=list, max_length=100)
    rollback: Text | None = None
    requirementCoverage: list[RequirementCoverageContent] = Field(default_factory=list, max_length=300)
    references: list[Text] = Field(default_factory=list, max_length=100)


class TaskContent(_CognitiveModel):
    taskKey: Annotated[str, StringConstraints(pattern=r"^TASK-[A-Z0-9-]+$", max_length=64)]
    title: ShortText
    description: Text
    kind: Literal["feature", "fix", "test", "chore", "docs"]
    dependsOn: list[Text] = Field(default_factory=list, max_length=100)
    verificationCriteria: list[Text] = Field(min_length=1, max_length=50)
    expectedTouches: list[Text] = Field(default_factory=list, max_length=100)
    requirementRefs: list[Annotated[str, StringConstraints(pattern=r"^REQ-[A-Z0-9-]+$")]] = Field(
        default_factory=list, max_length=100
    )
    choreJustification: Text | None = None


class ProductAgentOutput(_AgentOutputBase):
    prd: ProductPrdContent | None = None

    @model_validator(mode="after")
    def _validate_status_artifact(self) -> ProductAgentOutput:
        if self.status is OutputStatus.OK and self.prd is None:
            raise ValueError("OK product output requires prd")
        if self.status is not OutputStatus.OK and self.prd is not None:
            raise ValueError("non-OK product output must not contain prd")
        return self


class SpecificationAgentOutput(_AgentOutputBase):
    functionalSpecification: FunctionalSpecificationContent | None = None

    @model_validator(mode="after")
    def _validate_status_artifact(self) -> SpecificationAgentOutput:
        if self.status is OutputStatus.OK and self.functionalSpecification is None:
            raise ValueError("OK specification output requires functionalSpecification")
        if self.status is not OutputStatus.OK and self.functionalSpecification is not None:
            raise ValueError("non-OK specification output must not contain functionalSpecification")
        return self


class ArchitectureAgentOutput(_AgentOutputBase):
    architectureDocument: ArchitectureDocumentContent | None = None
    technicalSpecification: TechnicalSpecificationContent | None = None

    @model_validator(mode="after")
    def _validate_status_artifacts(self) -> ArchitectureAgentOutput:
        if self.status is OutputStatus.OK:
            if self.architectureDocument is None or self.technicalSpecification is None:
                raise ValueError("OK architecture output requires architectureDocument and technicalSpecification")
        elif self.architectureDocument is not None or self.technicalSpecification is not None:
            raise ValueError("non-OK architecture output must not contain artifacts")
        return self


class PlanningAgentOutput(_AgentOutputBase):
    implementationPlan: ImplementationPlanContent | None = None
    tasks: list[TaskContent] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def _validate_status_artifacts(self) -> PlanningAgentOutput:
        if self.status is OutputStatus.OK:
            if self.implementationPlan is None or not self.tasks:
                raise ValueError("OK planning output requires implementationPlan and at least one task")
        elif self.implementationPlan is not None or self.tasks:
            raise ValueError("non-OK planning output must not contain artifacts")
        return self
