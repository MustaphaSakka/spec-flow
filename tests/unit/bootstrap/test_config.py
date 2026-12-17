from __future__ import annotations

import pytest
from pydantic import ValidationError

from specflow.bootstrap.config import Settings
from specflow.bootstrap.seed_repositories import parse_repository_seed


def _settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "DATABASE_URL": "postgresql+psycopg://user:pass@localhost:5432/specflow",
        "GITHUB_WEBHOOK_SECRET": "webhook-secret",
    }
    values.update(overrides)
    return Settings.model_validate(values)


def test_settings_load_valid_configuration() -> None:
    settings = _settings()
    assert settings.github_webhook_secret.get_secret_value() == "webhook-secret"
    assert settings.github_webhook_secret_previous is None
    assert settings.webhook_max_body_bytes == 1_048_576
    assert settings.github_app_id is None


def test_settings_fail_without_database_url_or_secret() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"GITHUB_WEBHOOK_SECRET": "secret"})
    with pytest.raises(ValidationError):
        Settings.model_validate({"DATABASE_URL": "postgresql+psycopg://u:p@h/db"})


def test_settings_reject_blank_secret_and_invalid_limits() -> None:
    with pytest.raises(ValidationError):
        _settings(GITHUB_WEBHOOK_SECRET="   ")
    with pytest.raises(ValidationError):
        _settings(DATABASE_URL="   ")
    with pytest.raises(ValidationError):
        _settings(GITHUB_APP_ID=0)
    with pytest.raises(ValidationError):
        _settings(WEBHOOK_MAX_BODY_BYTES=0)


def test_settings_normalize_blank_previous_secret_to_none() -> None:
    settings = _settings(GITHUB_WEBHOOK_SECRET_PREVIOUS="   ")
    assert settings.github_webhook_secret_previous is None


def test_settings_read_environment_variables(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://u:p@h/db")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET", "env-secret")
    monkeypatch.setenv("GITHUB_WEBHOOK_SECRET_PREVIOUS", "old-env-secret")
    monkeypatch.setenv("GITHUB_APP_ID", "111222")
    monkeypatch.setenv("WEBHOOK_MAX_BODY_BYTES", "2048")
    settings = Settings()
    assert settings.github_webhook_secret.get_secret_value() == "env-secret"
    assert settings.github_webhook_secret_previous is not None
    assert settings.github_webhook_secret_previous.get_secret_value() == "old-env-secret"
    assert settings.github_app_id == 111222
    assert settings.webhook_max_body_bytes == 2048


def test_parse_repository_seed_applies_defaults_and_validates() -> None:
    repositories = parse_repository_seed(
        '[{"repository_id": 123456789, "installation_id": 987654, "full_name": "org/repo"}]'
    )
    assert len(repositories) == 1
    repo = repositories[0]
    assert repo.default_branch == "main"
    assert repo.activation_label.value == "specflow"
    assert repo.active is True
    assert repo.policy_version == "1"


def test_parse_repository_seed_rejects_invalid_shapes() -> None:
    with pytest.raises(ValueError):
        parse_repository_seed('{"repository_id": 1}')
    with pytest.raises(ValidationError):
        parse_repository_seed('[{"repository_id": 0, "installation_id": 1, "full_name": "org/repo"}]')
