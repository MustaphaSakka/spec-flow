from __future__ import annotations

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration M1 (variables d'environnement ou fichier .env)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
        case_sensitive=False,
    )

    database_url: str = Field(
        validation_alias=AliasChoices("DATABASE_URL", "database_url"),
        description="URL PostgreSQL",
    )
    github_webhook_secret: SecretStr = Field(
        validation_alias=AliasChoices("GITHUB_WEBHOOK_SECRET", "github_webhook_secret"),
    )
    github_webhook_secret_previous: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GITHUB_WEBHOOK_SECRET_PREVIOUS", "github_webhook_secret_previous"),
    )
    github_app_id: int | None = Field(
        default=None,
        validation_alias=AliasChoices("GITHUB_APP_ID", "github_app_id"),
        gt=0,
    )
    webhook_max_body_bytes: int = Field(
        default=1_048_576,
        validation_alias=AliasChoices("WEBHOOK_MAX_BODY_BYTES", "webhook_max_body_bytes"),
        gt=0,
        le=16_777_216,
    )

    @field_validator("database_url")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("DATABASE_URL must not be empty")
        return value

    @field_validator("github_webhook_secret")
    @classmethod
    def _validate_webhook_secret(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("GITHUB_WEBHOOK_SECRET must not be empty")
        return value

    @model_validator(mode="after")
    def _normalize_previous_secret(self) -> Settings:
        if self.github_webhook_secret_previous is not None:
            if not self.github_webhook_secret_previous.get_secret_value().strip():
                object.__setattr__(self, "github_webhook_secret_previous", None)
        return self
