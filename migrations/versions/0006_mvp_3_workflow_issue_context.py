"""MVP-3 — instantané d'issue GitHub borné sur workflow_runs

Revision ID: 0006_mvp_3_issue_context
Revises: 0005_mvp_2_human_approval
Create Date: 2026-12-18
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_mvp_3_issue_context"
down_revision: str | Sequence[str] | None = "0005_mvp_2_human_approval"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "workflow_runs",
        sa.Column("issue_context", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema="workflow",
    )


def downgrade() -> None:
    op.drop_column("workflow_runs", "issue_context", schema="workflow")
