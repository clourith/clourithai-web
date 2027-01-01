"""Add private text chunks for local knowledge search.

Revision ID: 0012_file_text_chunks
Revises: 0011_user_files
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0012_file_text_chunks"
down_revision = "0011_user_files"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "file_text_chunks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("file_id", sa.String(36), sa.ForeignKey("user_files.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("file_id", "chunk_index", name="uq_file_text_chunk_index"),
    )
    op.create_index("ix_file_text_chunks_file_id", "file_text_chunks", ["file_id"])
    op.create_index("ix_file_text_chunks_owner_user_id", "file_text_chunks", ["owner_user_id"])


def downgrade() -> None:
    op.drop_index("ix_file_text_chunks_owner_user_id", table_name="file_text_chunks")
    op.drop_index("ix_file_text_chunks_file_id", table_name="file_text_chunks")
    op.drop_table("file_text_chunks")
