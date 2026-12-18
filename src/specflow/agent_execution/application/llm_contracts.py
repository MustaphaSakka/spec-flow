from __future__ import annotations

from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..domain.value_objects import AgentName


class LlmRole(StrEnum):
    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


class LlmMessage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: LlmRole
    content: str = Field(min_length=1, max_length=500_000)


class LlmInvocationMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    workflow_run_id: UUID
    step_id: UUID
    step_name: str = Field(min_length=1, max_length=64)
    attempt: int = Field(ge=1)
    agent_name: AgentName
    prompt_version: str = Field(min_length=1, max_length=128)
    invocation_id: str = Field(min_length=1, max_length=256)
    correlation_id: str = Field(min_length=1, max_length=128)
    issue_number: int | None = Field(default=None, gt=0)


class LlmGenerationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int = Field(default=4096, gt=0, le=100_000)


class LlmUsage(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)
    estimated_cost_usd: float | None = Field(default=None, ge=0.0)


class LlmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    metadata: LlmInvocationMetadata
    messages: tuple[LlmMessage, ...] = Field(min_length=2, max_length=20)
    response_schema: dict[str, Any] | None = None
    schema_name: str | None = Field(default=None, max_length=128)
    model: str | None = Field(default=None, min_length=1, max_length=128)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: int = Field(default=4096, gt=0, le=100_000)

    @model_validator(mode="after")
    def _validate_messages(self) -> LlmRequest:
        if self.messages[0].role is not LlmRole.SYSTEM:
            raise ValueError("first LLM message must be the system instruction")
        if not any(message.role is LlmRole.USER for message in self.messages):
            raise ValueError("LLM request requires at least one user message")
        return self


class LlmResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str = Field(max_length=500_000)
    structured_output: dict[str, Any] | None = None
    provider: str = Field(min_length=1, max_length=128)
    model: str = Field(min_length=1, max_length=128)
    usage: LlmUsage = Field(default_factory=LlmUsage)
    finish_reason: str | None = Field(default=None, max_length=128)
    request_id: str | None = Field(default=None, max_length=256)
    latency_ms: float = Field(default=0.0, ge=0.0)
    attempts: int = Field(default=1, ge=1)
