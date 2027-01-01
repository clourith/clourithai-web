"""Add durable recurring automation schedules.

Revision ID: 0018_automation_schedules
Revises: 0017_agent_reviews
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0018_automation_schedules"
down_revision = "0017_agent_reviews"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "automation_schedules",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("template_id", sa.String(36), sa.ForeignKey("automation_templates.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("interval_seconds", sa.Integer(), nullable=False),
        sa.Column("input_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_automation_schedules_owner_user_id", "automation_schedules", ["owner_user_id"])
    op.create_index("ix_automation_schedules_template_id", "automation_schedules", ["template_id"])
    op.create_index("ix_automation_schedules_active", "automation_schedules", ["active"])
    op.create_index("ix_automation_schedules_next_run_at", "automation_schedules", ["next_run_at"])


def downgrade() -> None:
    op.drop_index("ix_automation_schedules_next_run_at", table_name="automation_schedules")
    op.drop_index("ix_automation_schedules_active", table_name="automation_schedules")
    op.drop_index("ix_automation_schedules_template_id", table_name="automation_schedules")
    op.drop_index("ix_automation_schedules_owner_user_id", table_name="automation_schedules")
    op.drop_table("automation_schedules")
