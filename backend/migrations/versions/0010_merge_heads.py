"""Merge automation and integration schema branches.

Revision ID: 0010_merge_heads
Revises: 0009_task_run_automation_link, 0007_integration_connections
Create Date: 2027-01-01
"""
from alembic import op

revision = "0010_merge_heads"
down_revision = ("0009_task_run_automation_link", "0007_integration_connections")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
