"""Add non-executable administrator action proposals.

Revision ID: 0023_admin_action_proposals
Revises: 0022
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0023_admin_action_proposals"
down_revision = "0022_integration_operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "admin_action_proposals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_by_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reviewed_by_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("action_name", sa.String(100), nullable=False),
        sa.Column("resource_type", sa.String(60), nullable=False),
        sa.Column("resource_id", sa.String(200), nullable=True),
        sa.Column("parameters_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("summary", sa.String(500), nullable=False),
        sa.Column("risk_level", sa.String(16), nullable=False, server_default="medium"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("execution_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("review_note", sa.String(500), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("created_by_user_id", "idempotency_key", name="uq_admin_action_proposal_idempotency"),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'expired', 'cancelled')",
            name="ck_admin_action_proposal_status",
        ),
        sa.CheckConstraint("execution_enabled = false", name="ck_admin_action_proposal_execution_disabled"),
    )
    op.create_index("ix_admin_action_proposals_created_by_user_id", "admin_action_proposals", ["created_by_user_id"])
    op.create_index("ix_admin_action_proposals_reviewed_by_user_id", "admin_action_proposals", ["reviewed_by_user_id"])
    op.create_index("ix_admin_action_proposals_status", "admin_action_proposals", ["status"])
    op.create_index("ix_admin_action_proposals_expires_at", "admin_action_proposals", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_admin_action_proposals_expires_at", table_name="admin_action_proposals")
    op.drop_index("ix_admin_action_proposals_status", table_name="admin_action_proposals")
    op.drop_index("ix_admin_action_proposals_reviewed_by_user_id", table_name="admin_action_proposals")
    op.drop_index("ix_admin_action_proposals_created_by_user_id", table_name="admin_action_proposals")
    op.drop_table("admin_action_proposals")
