"""Link automation executions to task runs.

Revision ID: 0009_task_run_automation_link
Revises: 0008_automation_access
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0009_task_run_automation_link"
down_revision = "0008_automation_access"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("automation_runs", sa.Column(
        "task_run_id", sa.String(36),
        sa.ForeignKey("task_runs.id", ondelete="SET NULL"),
        nullable=True,
    ))
    op.create_index("ix_automation_runs_task_run_id", "automation_runs", ["task_run_id"])


def downgrade() -> None:
    op.drop_index("ix_automation_runs_task_run_id", table_name="automation_runs")
    op.drop_column("automation_runs", "task_run_id")
