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
    # Batch mode is required because SQLite cannot ALTER TABLE to add a FK.
    with op.batch_alter_table("automation_runs") as batch_op:
        batch_op.add_column(sa.Column("task_run_id", sa.String(36), nullable=True))
        batch_op.create_foreign_key(
            "fk_automation_runs_task_run_id_task_runs",
            "task_runs",
            ["task_run_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index("ix_automation_runs_task_run_id", "automation_runs", ["task_run_id"])


def downgrade() -> None:
    op.drop_index("ix_automation_runs_task_run_id", table_name="automation_runs")
    with op.batch_alter_table("automation_runs") as batch_op:
        batch_op.drop_constraint("fk_automation_runs_task_run_id_task_runs", type_="foreignkey")
        batch_op.drop_column("task_run_id")
