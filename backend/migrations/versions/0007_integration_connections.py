"""Add user-owned external integration connections.

Revision ID: 0007_integration_connections
Revises: 0006_project_tasks
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0007_integration_connections"
down_revision = "0006_project_tasks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "integration_connections",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("credential_id", sa.String(36), sa.ForeignKey("user_api_credentials.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("external_account_id", sa.String(120), nullable=False),
        sa.Column("external_username", sa.String(120), nullable=False),
        sa.Column("scopes_json", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("last_verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("owner_user_id", "provider", "external_account_id",
                            name="uq_integration_owner_provider_account"),
    )
    op.create_index("ix_integration_connections_owner_user_id", "integration_connections", ["owner_user_id"])
    op.create_index("ix_integration_connections_credential_id", "integration_connections", ["credential_id"])
    op.create_index("ix_integration_connections_provider", "integration_connections", ["provider"])
    op.create_index("ix_integration_connections_status", "integration_connections", ["status"])


def downgrade() -> None:
    op.drop_index("ix_integration_connections_status", table_name="integration_connections")
    op.drop_index("ix_integration_connections_provider", table_name="integration_connections")
    op.drop_index("ix_integration_connections_credential_id", table_name="integration_connections")
    op.drop_index("ix_integration_connections_owner_user_id", table_name="integration_connections")
    op.drop_table("integration_connections")
