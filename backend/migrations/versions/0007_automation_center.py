"""Add administrator-approved automation templates and private runs.

Revision ID: 0007_automation_center
Revises: 0006_project_tasks
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_automation_center"
down_revision = "0006_project_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "automation_templates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workflow_key", sa.String(80), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("webhook_path", sa.String(180), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("requires_confirmation", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_by_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("workflow_key", name="uq_automation_templates_workflow_key"),
    )
    op.create_index("ix_automation_templates_workflow_key", "automation_templates", ["workflow_key"])
    op.create_index("ix_automation_templates_enabled", "automation_templates", ["enabled"])

    op.create_table(
        "automation_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("template_id", sa.String(36), sa.ForeignKey("automation_templates.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("input_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("response_summary", sa.String(240), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_automation_runs_user_idempotency"),
    )
    op.create_index("ix_automation_runs_template_id", "automation_runs", ["template_id"])
    op.create_index("ix_automation_runs_user_id", "automation_runs", ["user_id"])
    op.create_index("ix_automation_runs_status", "automation_runs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_automation_runs_status", table_name="automation_runs")
    op.drop_index("ix_automation_runs_user_id", table_name="automation_runs")
    op.drop_index("ix_automation_runs_template_id", table_name="automation_runs")
    op.drop_table("automation_runs")
    op.drop_index("ix_automation_templates_enabled", table_name="automation_templates")
    op.drop_index("ix_automation_templates_workflow_key", table_name="automation_templates")
    op.drop_table("automation_templates")
