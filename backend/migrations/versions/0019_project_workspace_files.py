"""Add private project workspace files.

Revision ID: 0019_project_workspace_files
Revises: 0018_automation_schedules
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0019_project_workspace_files"
down_revision = "0018_automation_schedules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_workspace_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("relative_path", sa.String(500), nullable=False),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("project_id", "relative_path", name="uq_project_workspace_relative_path"),
    )
    op.create_index("ix_project_workspace_files_project_id", "project_workspace_files", ["project_id"])
    op.create_index("ix_project_workspace_files_owner_user_id", "project_workspace_files", ["owner_user_id"])


def downgrade() -> None:
    op.drop_index("ix_project_workspace_files_owner_user_id", table_name="project_workspace_files")
    op.drop_index("ix_project_workspace_files_project_id", table_name="project_workspace_files")
    op.drop_table("project_workspace_files")
