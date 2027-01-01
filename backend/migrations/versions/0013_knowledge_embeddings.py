"""Add per-user local embedding index for knowledge retrieval.

Revision ID: 0013_knowledge_embeddings
Revises: 0012_file_text_chunks
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0013_knowledge_embeddings"
down_revision = "0012_file_text_chunks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "file_chunk_embeddings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("chunk_id", sa.String(36), sa.ForeignKey("file_text_chunks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("embedding_model", sa.String(120), nullable=False),
        sa.Column("embedding_json", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("chunk_id", "embedding_model", name="uq_file_chunk_embedding_model"),
    )
    op.create_index("ix_file_chunk_embeddings_owner_user_id", "file_chunk_embeddings", ["owner_user_id"])
    op.create_index("ix_file_chunk_embeddings_model", "file_chunk_embeddings", ["embedding_model"])


def downgrade() -> None:
    op.drop_index("ix_file_chunk_embeddings_model", table_name="file_chunk_embeddings")
    op.drop_index("ix_file_chunk_embeddings_owner_user_id", table_name="file_chunk_embeddings")
    op.drop_table("file_chunk_embeddings")
