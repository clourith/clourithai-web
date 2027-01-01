"""Add one-off scheduling to automation runs.

Revision ID: 0014_automation_scheduling
Revises: 0013_knowledge_embeddings
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0014_automation_scheduling"
down_revision = "0013_knowledge_embeddings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "automation_runs",
        sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_automation_runs_scheduled_for",
        "automation_runs",
        ["scheduled_for"],
    )


def downgrade() -> None:
    op.drop_index("ix_automation_runs_scheduled_for", table_name="automation_runs")
    op.drop_column("automation_runs", "scheduled_for")
