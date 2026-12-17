from __future__ import annotations

import json
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine

from ..github_integration.adapters.outbound.persistence.repositories import seed_registered_repositories
from ..github_integration.domain.model import RegisteredRepository
from ..github_integration.domain.value_objects import InstallationId, LabelName, RepositoryId
from .config import Settings
from .container import build_engine


class RepositorySeedItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    repository_id: int = Field(gt=0)
    installation_id: int = Field(gt=0)
    full_name: str = Field(min_length=1, max_length=200)
    default_branch: str = Field(default="main", min_length=1, max_length=255)
    activation_label: str = Field(default="specflow", min_length=1, max_length=100)
    active: bool = True
    policy_version: str = Field(default="1", min_length=1, max_length=50)


def parse_repository_seed(raw: str) -> list[RegisteredRepository]:
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("repositories configuration must be a JSON array")
    items = [RepositorySeedItem.model_validate(entry) for entry in data]
    return [
        RegisteredRepository(
            repository_id=RepositoryId(item.repository_id),
            installation_id=InstallationId(item.installation_id),
            full_name=item.full_name,
            default_branch=item.default_branch,
            activation_label=LabelName(item.activation_label),
            active=item.active,
            policy_version=item.policy_version,
        )
        for item in items
    ]


def seed_from_json(engine: Engine, raw: str) -> int:
    repositories = parse_repository_seed(raw)
    seed_registered_repositories(engine, repositories, now=datetime.now(tz=UTC))
    return len(repositories)


def main() -> int:  # pragma: no cover - point d'entrée opérationnel
    import os

    settings = Settings()  # type: ignore[call-arg]
    raw = os.environ.get("GITHUB_REPOSITORIES_JSON")
    if not raw:
        return 0
    engine = build_engine(settings.database_url)
    return seed_from_json(engine, raw)


if __name__ == "__main__":  # pragma: no cover - point d'entrée opérationnel
    raise SystemExit(main())
