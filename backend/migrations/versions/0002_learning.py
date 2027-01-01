"""Add learning runs and model observations.

Revision ID: 0002_learning
Revises: 0001_initial
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_learning"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "learning_runs",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("objective", sa.Text(), nullable=False),
        sa.Column("task_type", sa.String(length=80), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
    )
    op.create_index("ix_learning_runs_task_type", "learning_runs", ["task_type"])
    op.create_index("ix_learning_runs_scope", "learning_runs", ["scope"])
    op.create_index("ix_learning_runs_scope_id", "learning_runs", ["scope_id"])
    op.create_index("ix_learning_runs_status", "learning_runs", ["status"])

    op.create_table(
        "learning_observations",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("run_id", sa.String(length=36), sa.ForeignKey("learning_runs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_type", sa.String(length=40), nullable=False),
        sa.Column("source_ref", sa.String(length=500), nullable=False),
        sa.Column("model", sa.String(length=200), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata_json", sa.Text(), nullable=False),
        sa.Column("review_status", sa.String(length=16), nullable=False),
        sa.Column("relevance_score", sa.Integer(), nullable=True),
        sa.Column("factuality_score", sa.Integer(), nullable=True),
        sa.Column("usefulness_score", sa.Integer(), nullable=True),
        sa.Column("review_notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("CURRENT_TIMESTAMP"), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_learning_observations_run_id", "learning_observations", ["run_id"])
    op.create_index("ix_learning_observations_review_status", "learning_observations", ["review_status"])


def downgrade() -> None:
    op.drop_index("ix_learning_observations_review_status", table_name="learning_observations")
    op.drop_index("ix_learning_observations_run_id", table_name="learning_observations")
    op.drop_table("learning_observations")
    op.drop_index("ix_learning_runs_status", table_name="learning_runs")
    op.drop_index("ix_learning_runs_scope_id", table_name="learning_runs")
    op.drop_index("ix_learning_runs_scope", table_name="learning_runs")
    op.drop_index("ix_learning_runs_task_type", table_name="learning_runs")
    op.drop_table("learning_runs")
