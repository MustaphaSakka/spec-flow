from __future__ import annotations

import os
from pathlib import Path

import pytest

from specflow.github_integration.adapters.outbound.github.app_auth import CachingGitHubTokenProvider
from specflow.github_integration.adapters.outbound.github.jwt_signer import Rs256JwtSigner
from specflow.github_integration.adapters.outbound.github.rest_client import GitHubRestApi, GitHubRestConfig

_REAL_ENABLED = os.environ.get("SPECFLOW_GITHUB_REAL_TESTS") == "1"


@pytest.mark.skipif(
    not _REAL_ENABLED,
    reason=(
        "opt-in real GitHub App validation test (set SPECFLOW_GITHUB_REAL_TESTS=1 with explicit "
        "SPECFLOW_GITHUB_REAL_APP_ID, SPECFLOW_GITHUB_REAL_PRIVATE_KEY_PATH, "
        "SPECFLOW_GITHUB_REAL_INSTALLATION_ID, SPECFLOW_GITHUB_REAL_REPOSITORY and explicit authorization)"
    ),
)
def test_real_github_app_token_and_branch_read_only_opt_in() -> None:
    app_id_raw = os.environ["SPECFLOW_GITHUB_REAL_APP_ID"]
    key_path = Path(os.environ["SPECFLOW_GITHUB_REAL_PRIVATE_KEY_PATH"])
    installation_id = int(os.environ["SPECFLOW_GITHUB_REAL_INSTALLATION_ID"])
    repository = os.environ["SPECFLOW_GITHUB_REAL_REPOSITORY"]
    base_branch = os.environ.get("SPECFLOW_GITHUB_REAL_BASE_BRANCH", "main")
    api_url = os.environ.get("SPECFLOW_GITHUB_API_URL", "https://api.github.com")
    signer = Rs256JwtSigner(app_id=int(app_id_raw), private_key_pem=key_path.read_text(encoding="utf-8"))
    api = GitHubRestApi(
        config=GitHubRestConfig(api_base_url=api_url, max_attempts=2, timeout_seconds=15.0),
        app_jwt=signer,
    )
    provider = CachingGitHubTokenProvider(api=api)
    token = provider.get_token(installation_id, repository)
    head = api.get_branch_head(repository, base_branch, token)
    assert token.expires_at is not None
    assert head is not None and len(head) in (40, 64)
    # Validation en lecture seule uniquement : aucune branche poussée, aucune PR créée ou fusionnée.
