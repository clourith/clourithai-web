"""Add explicit per-user grants for automation templates.

Revision ID: 0008_automation_access
Revises: 0007_automation_center
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_automation_access"
down_revision = "0007_automation_center"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "automation_access_grants",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("template_id", sa.String(36), sa.ForeignKey("automation_templates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("allowed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("user_id", "template_id", name="uq_automation_access_user_template"),
    )
    op.create_index("ix_automation_access_grants_user_id", "automation_access_grants", ["user_id"])
    op.create_index("ix_automation_access_grants_template_id", "automation_access_grants", ["template_id"])


def downgrade() -> None:
    op.drop_index("ix_automation_access_grants_template_id", table_name="automation_access_grants")
    op.drop_index("ix_automation_access_grants_user_id", table_name="automation_access_grants")
    op.drop_table("automation_access_grants")
