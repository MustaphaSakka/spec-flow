from __future__ import annotations

from pathlib import Path

import pytest

from specflow.bootstrap.mvp import MvpScenarioConfig
from specflow.bootstrap.mvp4 import Mvp4Config
from specflow.bootstrap.mvp5 import (
    GitHubRuntimeConfig,
    Mvp5Config,
    build_github_runtime_config_from_env,
)


def test_github_runtime_config_requires_explicit_env_secret_and_redacts_repr() -> None:
    with pytest.raises(ValueError):
        build_github_runtime_config_from_env({})
    with pytest.raises(ValueError):
        build_github_runtime_config_from_env({"SPECFLOW_GITHUB_APP_ID": "42"})
    with pytest.raises(ValueError):
        build_github_runtime_config_from_env(
            {"SPECFLOW_GITHUB_APP_ID": "not-int", "SPECFLOW_GITHUB_APP_PRIVATE_KEY": "x"}
        )
    config = build_github_runtime_config_from_env(
        {
            "SPECFLOW_GITHUB_APP_ID": "4242",
            "SPECFLOW_GITHUB_APP_PRIVATE_KEY": "line1\\nline2",
            "SPECFLOW_GITHUB_API_URL": "https://github.example.invalid/api/v3",
            "SPECFLOW_GITHUB_TIMEOUT_SECONDS": "5.5",
            "SPECFLOW_GITHUB_MAX_ATTEMPTS": "4",
            "SPECFLOW_GITHUB_BASE_BACKOFF_SECONDS": "0.2",
            "SPECFLOW_GITHUB_MAX_BACKOFF_SECONDS": "2.0",
            "SPECFLOW_GITHUB_JITTER_RATIO": "0.1",
            "SPECFLOW_GITHUB_TOKEN_REFRESH_MARGIN_SECONDS": "30",
        }
    )
    assert config.app_id == 4242
    assert config.private_key_pem == "line1\nline2"
    assert config.api_base_url == "https://github.example.invalid/api/v3"
    assert config.timeout_seconds == 5.5
    assert config.max_attempts == 4
    assert config.token_refresh_margin_seconds == 30
    assert "line1" not in repr(config)
    assert "PRIVATE KEY" not in repr(config)
    with pytest.raises(ValueError):
        GitHubRuntimeConfig(app_id=1, private_key_pem="")


def test_github_runtime_config_can_read_private_key_path(tmp_path: Path) -> None:
    key_file = tmp_path / "app.pem"
    key_file.write_text("fixture-key-content\n", encoding="utf-8")
    config = build_github_runtime_config_from_env(
        {
            "SPECFLOW_GITHUB_APP_ID": "7",
            "SPECFLOW_GITHUB_APP_PRIVATE_KEY_PATH": str(key_file),
        }
    )
    assert config.private_key_pem == "fixture-key-content\n"
    assert "fixture-key-content" not in repr(config)


def test_mvp5_scenario_requires_cognitive_mvp4_and_persisted_approvals() -> None:
    github = GitHubRuntimeConfig(app_id=1, private_key_pem="not-disclosed")
    mvp5 = Mvp5Config(github=github)
    with pytest.raises(ValueError):
        MvpScenarioConfig(mvp5=mvp5)
    with pytest.raises(ValueError):
        MvpScenarioConfig(agent_mode="simulated", mvp4=Mvp4Config.__new__(Mvp4Config), mvp5=mvp5)
    assert mvp5.github is github
    assert "not-disclosed" not in repr(mvp5)
