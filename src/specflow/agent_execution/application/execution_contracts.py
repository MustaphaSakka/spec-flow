from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

CodingAction = Literal[
    "list_files",
    "read_file",
    "search_text",
    "write_file",
    "create_file",
    "commit",
    "run_command",
    "finish",
]


class _ExecutionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CodingActionOutput(_ExecutionOutput):
    action: CodingAction
    path: str | None = Field(default=None, max_length=500)
    query: str | None = Field(default=None, max_length=200)
    content: str | None = Field(default=None, max_length=200_000)
    message: str | None = Field(default=None, max_length=2000)
    task_keys: list[str] = Field(default_factory=list, max_length=100)
    command_id: str | None = Field(default=None, max_length=64)
    summary: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_action_fields(self) -> CodingActionOutput:
        if self.action in ("read_file", "write_file", "create_file") and not self.path:
            raise ValueError(f"action {self.action} requires path")
        if self.action in ("write_file", "create_file") and self.content is None:
            raise ValueError(f"action {self.action} requires content")
        if self.action == "search_text" and not self.query:
            raise ValueError("action search_text requires query")
        if self.action == "commit" and not self.message:
            raise ValueError("action commit requires message")
        if self.action == "run_command" and not self.command_id:
            raise ValueError("action run_command requires command_id")
        if self.action == "finish" and not self.summary:
            raise ValueError("action finish requires summary")
        return self


class TestingPlanOutput(_ExecutionOutput):
    command_ids: list[str] = Field(min_length=1, max_length=10)
    rationale: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _validate_commands(self) -> TestingPlanOutput:
        if any(not item.strip() or len(item) > 64 for item in self.command_ids):
            raise ValueError("command_ids must be non-empty identifiers")
        if len(set(self.command_ids)) != len(self.command_ids):
            raise ValueError("command_ids must not contain duplicates")
        return self


class TestingAnalysisOutput(_ExecutionOutput):
    summary: str = Field(min_length=1, max_length=2000)
    failure_category: Literal["CODE", "ENVIRONMENT", "UNCLEAR"] = "UNCLEAR"
    recommendations: list[str] = Field(default_factory=list, max_length=20)
