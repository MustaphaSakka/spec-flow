"""MVP-1 — feedback structuré de correction sur workflow_runs

Revision ID: 0004_mvp_1_workflow_feedback
Revises: 0003_m3_1_eventing_workflow
Create Date: 2026-12-17
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004_mvp_1_workflow_feedback"
down_revision: str | Sequence[str] | None = "0003_m3_1_eventing_workflow"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "workflow_runs",
        sa.Column("feedback", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        schema="workflow",
    )


def downgrade() -> None:
    op.drop_column("workflow_runs", "feedback", schema="workflow")
