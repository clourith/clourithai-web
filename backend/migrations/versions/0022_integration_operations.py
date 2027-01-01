"""Add idempotency ledger for external integration writes.

Revision ID: 0022_integration_operations
Revises: 0021_automation_progress
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0022_integration_operations"
down_revision = "0021_automation_progress"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "integration_operations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("connection_id", sa.String(36), sa.ForeignKey("integration_connections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("operation", sa.String(40), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="in_progress"),
        sa.Column("response_json", sa.Text(), nullable=True),
        sa.Column("error_detail", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint(
            "owner_user_id", "connection_id", "operation", "idempotency_key",
            name="uq_integration_operation_idempotency",
        ),
    )
    op.create_index("ix_integration_operations_owner_user_id", "integration_operations", ["owner_user_id"])
    op.create_index("ix_integration_operations_connection_id", "integration_operations", ["connection_id"])
    op.create_index("ix_integration_operations_status", "integration_operations", ["status"])


def downgrade() -> None:
    op.drop_index("ix_integration_operations_status", table_name="integration_operations")
    op.drop_index("ix_integration_operations_connection_id", table_name="integration_operations")
    op.drop_index("ix_integration_operations_owner_user_id", table_name="integration_operations")
    op.drop_table("integration_operations")
