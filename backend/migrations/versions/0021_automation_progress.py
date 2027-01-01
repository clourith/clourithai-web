"""Persist authenticated n8n workflow progress.

Revision ID: 0021_automation_progress
Revises: 0020_model_execution_leases
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0021_automation_progress"
down_revision = "0020_model_execution_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("automation_runs", sa.Column("progress_stage", sa.String(length=80), nullable=True))
    op.add_column("automation_runs", sa.Column("progress_percent", sa.Integer(), nullable=True))
    op.add_column("automation_runs", sa.Column("progress_sequence", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("automation_runs", "progress_sequence")
    op.drop_column("automation_runs", "progress_percent")
    op.drop_column("automation_runs", "progress_stage")
