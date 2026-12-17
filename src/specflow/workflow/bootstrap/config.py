from __future__ import annotations

from pathlib import Path

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class WorkflowSettings(BaseSettings):
    """Configuration M3.1 (Event Delivery & Workflow Orchestrator)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    database_url: str = Field(validation_alias=AliasChoices("DATABASE_URL", "database_url"))
    content_store_path: Path = Field(
        default=Path("./.specflow-content"),
        validation_alias=AliasChoices("SPECIFICATION_CONTENT_STORE_PATH", "content_store_path"),
    )
    profile_key: str = Field(
        default="minimal",
        validation_alias=AliasChoices("WORKFLOW_SDD_PROFILE_KEY", "profile_key"),
    )
    profile_version: int = Field(
        default=1,
        gt=0,
        validation_alias=AliasChoices("WORKFLOW_SDD_PROFILE_VERSION", "profile_version"),
    )
    max_attempts_per_step: int = Field(
        default=3,
        gt=0,
        validation_alias=AliasChoices("WORKFLOW_MAX_ATTEMPTS_PER_STEP", "max_attempts_per_step"),
    )
    step_lease_ttl_seconds: int = Field(
        default=30,
        gt=0,
        validation_alias=AliasChoices("WORKFLOW_STEP_LEASE_TTL_SECONDS", "step_lease_ttl_seconds"),
    )
    inbox_lease_ttl_seconds: int = Field(
        default=30,
        gt=0,
        validation_alias=AliasChoices("EVENTING_INBOX_LEASE_TTL_SECONDS", "inbox_lease_ttl_seconds"),
    )
    inbox_max_attempts: int = Field(
        default=5,
        gt=0,
        validation_alias=AliasChoices("EVENTING_INBOX_MAX_ATTEMPTS", "inbox_max_attempts"),
    )

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("DATABASE_URL must not be empty")
        return value
