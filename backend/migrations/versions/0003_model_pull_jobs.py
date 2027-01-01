"""Persist Ollama model pull jobs.

Revision ID: 0003_model_pull_jobs
Revises: 0002_learning
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0003_model_pull_jobs"
down_revision = "0002_learning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_pull_jobs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("model_name", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("phase", sa.String(length=120), nullable=False),
        sa.Column("progress_percent", sa.Float(), nullable=True),
        sa.Column("total_bytes", sa.Integer(), nullable=True),
        sa.Column("completed_bytes", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
    )
    op.create_index("ix_model_pull_jobs_model_name", "model_pull_jobs", ["model_name"])
    op.create_index("ix_model_pull_jobs_status", "model_pull_jobs", ["status"])


def downgrade() -> None:
    op.drop_index("ix_model_pull_jobs_status", table_name="model_pull_jobs")
    op.drop_index("ix_model_pull_jobs_model_name", table_name="model_pull_jobs")
    op.drop_table("model_pull_jobs")
