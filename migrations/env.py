from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from specflow.code_repository.adapters.outbound.persistence.tables import (
    metadata as code_repository_metadata,
)
from specflow.event_delivery.adapters.persistence.tables import (
    metadata as eventing_metadata,
)
from specflow.github_integration.adapters.outbound.persistence.tables import (
    metadata as github_metadata,
)
from specflow.human_approval.adapters.outbound.persistence.tables import (
    metadata as approval_metadata,
)
from specflow.quality_review.adapters.outbound.persistence.tables import (
    metadata as quality_review_metadata,
)
from specflow.specification.adapters.outbound.persistence.tables import (
    metadata as specification_metadata,
)
from specflow.workflow.adapters.persistence.tables import (
    metadata as workflow_metadata,
)

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = [
    github_metadata,
    specification_metadata,
    eventing_metadata,
    workflow_metadata,
    approval_metadata,
    code_repository_metadata,
    quality_review_metadata,
]


def _database_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    env_url = os.environ.get("DATABASE_URL")
    if not env_url:
        raise RuntimeError("DATABASE_URL is required to run migrations")
    return env_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        context.configure(
            connection=connection, target_metadata=target_metadata, include_schemas=True, compare_type=True
        )
        with context.begin_transaction():
            context.run_migrations()
        return

    engine = create_engine(_database_url(), poolclass=pool.NullPool)
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                include_schemas=True,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
