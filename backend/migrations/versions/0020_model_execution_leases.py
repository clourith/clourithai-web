"""Add persistent per-user model execution leases.

Revision ID: 0020_model_execution_leases
Revises: 0019_project_workspace_files
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0020_model_execution_leases"
down_revision = "0019_project_workspace_files"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_execution_leases",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("grant_resource_type", sa.String(32), nullable=False),
        sa.Column("grant_resource_id", sa.String(200), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
    )
    op.create_index("ix_model_execution_leases_user_id", "model_execution_leases", ["user_id"])
    op.create_index("ix_model_execution_leases_model", "model_execution_leases", ["model"])
    op.create_index("ix_model_execution_leases_expires_at", "model_execution_leases", ["expires_at"])
    op.create_index(
        "ix_model_execution_lease_scope_expiry", "model_execution_leases",
        ["user_id", "grant_resource_type", "grant_resource_id", "expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_model_execution_lease_scope_expiry", table_name="model_execution_leases")
    op.drop_index("ix_model_execution_leases_expires_at", table_name="model_execution_leases")
    op.drop_index("ix_model_execution_leases_model", table_name="model_execution_leases")
    op.drop_index("ix_model_execution_leases_user_id", table_name="model_execution_leases")
    op.drop_table("model_execution_leases")
