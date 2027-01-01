"""Add user-owned private file metadata.

Revision ID: 0011_user_files
Revises: 0010_merge_heads
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0011_user_files"
down_revision = "0010_merge_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_files",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("original_name", sa.String(255), nullable=False),
        sa.Column("storage_key", sa.String(500), nullable=False, unique=True),
        sa.Column("media_type", sa.String(160), nullable=False, server_default="application/octet-stream"),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_user_files_owner_user_id", "user_files", ["owner_user_id"])


def downgrade() -> None:
    op.drop_index("ix_user_files_owner_user_id", table_name="user_files")
    op.drop_table("user_files")
