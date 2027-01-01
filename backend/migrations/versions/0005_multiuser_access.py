"""Add multiuser identities, model grants and encrypted personal credentials.

Revision ID: 0005_multiuser_access
Revises: 0004_auth_sessions
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_multiuser_access"
down_revision = "0004_auth_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("username", sa.String(length=80), nullable=False),
        sa.Column("username_normalized", sa.String(length=80), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("password_hash", sa.String(length=512), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False, server_default="user"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("username_normalized", name="uq_users_username_normalized"),
    )
    op.create_index("ix_users_username_normalized", "users", ["username_normalized"])
    op.create_index("ix_users_email", "users", ["email"])
    op.create_index("ix_users_role", "users", ["role"])
    op.create_index("ix_users_is_active", "users", ["is_active"])

    # Nullable during the staged migration. The application must never expose
    # legacy rows until an explicit owner/backfill policy has been applied.
    with op.batch_alter_table("auth_sessions") as batch:
        batch.add_column(sa.Column("user_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key("fk_auth_sessions_user_id_users", "users", ["user_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_auth_sessions_user_id", ["user_id"])

    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("user_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key("fk_conversations_user_id_users", "users", ["user_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_conversations_user_id", ["user_id"])

    with op.batch_alter_table("memories") as batch:
        batch.add_column(sa.Column("user_id", sa.String(length=36), nullable=True))
        batch.create_foreign_key("fk_memories_user_id_users", "users", ["user_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_memories_user_id", ["user_id"])

    op.add_column("login_attempts", sa.Column("account_hash", sa.String(length=64), nullable=True))
    op.create_index("ix_login_attempts_account_hash", "login_attempts", ["account_hash"])

    op.create_table(
        "model_access_grants",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_type", sa.String(length=32), nullable=False),
        sa.Column("resource_id", sa.String(length=200), nullable=False, server_default="*"),
        sa.Column("allowed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("max_concurrent", sa.Integer(), nullable=True),
        sa.Column("budget_limit_micros", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("user_id", "resource_type", "resource_id", name="uq_model_grant_user_resource"),
    )
    op.create_index("ix_model_access_grants_user_id", "model_access_grants", ["user_id"])
    op.create_index("ix_model_access_grants_resource_type", "model_access_grants", ["resource_type"])

    op.create_table(
        "user_api_credentials",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider", sa.String(length=80), nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("encrypted_secret", sa.Text(), nullable=False),
        sa.Column("nonce", sa.String(length=128), nullable=False),
        sa.Column("key_version", sa.String(length=80), nullable=False),
        sa.Column("masked_suffix", sa.String(length=12), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("user_id", "provider", "label", name="uq_user_api_credential_label"),
    )
    op.create_index("ix_user_api_credentials_user_id", "user_api_credentials", ["user_id"])
    op.create_index("ix_user_api_credentials_provider", "user_api_credentials", ["provider"])
    op.create_index("ix_user_api_credentials_is_active", "user_api_credentials", ["is_active"])


def downgrade() -> None:
    op.drop_index("ix_user_api_credentials_is_active", table_name="user_api_credentials")
    op.drop_index("ix_user_api_credentials_provider", table_name="user_api_credentials")
    op.drop_index("ix_user_api_credentials_user_id", table_name="user_api_credentials")
    op.drop_table("user_api_credentials")
    op.drop_index("ix_model_access_grants_resource_type", table_name="model_access_grants")
    op.drop_index("ix_model_access_grants_user_id", table_name="model_access_grants")
    op.drop_table("model_access_grants")
    op.drop_index("ix_login_attempts_account_hash", table_name="login_attempts")
    op.drop_column("login_attempts", "account_hash")
    with op.batch_alter_table("memories") as batch:
        batch.drop_index("ix_memories_user_id")
        batch.drop_constraint("fk_memories_user_id_users", type_="foreignkey")
        batch.drop_column("user_id")
    with op.batch_alter_table("conversations") as batch:
        batch.drop_index("ix_conversations_user_id")
        batch.drop_constraint("fk_conversations_user_id_users", type_="foreignkey")
        batch.drop_column("user_id")
    with op.batch_alter_table("auth_sessions") as batch:
        batch.drop_index("ix_auth_sessions_user_id")
        batch.drop_constraint("fk_auth_sessions_user_id_users", type_="foreignkey")
        batch.drop_column("user_id")
    op.drop_index("ix_users_is_active", table_name="users")
    op.drop_index("ix_users_role", table_name="users")
    op.drop_index("ix_users_email", table_name="users")
    op.drop_index("ix_users_username_normalized", table_name="users")
    op.drop_table("users")
