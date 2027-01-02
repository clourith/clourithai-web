"""Add administrator-managed image models and private generation jobs.

Revision ID: 0024_image_jobs
Revises: 0023_admin_action_proposals
Create Date: 2027-01-02
"""
from alembic import op
import sqlalchemy as sa

revision = "0024_image_jobs"
down_revision = "0023_admin_action_proposals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "image_models",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("checkpoint_file", sa.String(255), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("license_id", sa.String(120), nullable=False),
        sa.Column("source_url", sa.String(1000), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending_review"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("installed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by_user_id", sa.String(36),
                  sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("slug", name="uq_image_models_slug"),
        sa.CheckConstraint(
            "status IN ('disabled', 'pending_review', 'ready', 'unavailable')",
            name="ck_image_models_status",
        ),
    )
    op.create_index("ix_image_models_status", "image_models", ["status"])
    op.create_index("ix_image_models_enabled", "image_models", ["enabled"])

    op.create_table(
        "image_jobs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner_user_id", sa.String(36),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("model_id", sa.String(36),
                  sa.ForeignKey("image_models.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("prompt", sa.Text(), nullable=False),
        sa.Column("negative_prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("width", sa.Integer(), nullable=False, server_default="512"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="512"),
        sa.Column("steps", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("seed", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("progress_percent", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("progress_stage", sa.String(80), nullable=False, server_default="queued"),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("output_storage_key", sa.String(500), nullable=True),
        sa.Column("output_sha256", sa.String(64), nullable=True),
        sa.Column("error_code", sa.String(80), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("owner_user_id", "idempotency_key",
                            name="uq_image_jobs_idempotency"),
        sa.UniqueConstraint("output_storage_key", name="uq_image_jobs_output_storage_key"),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'cancelled')",
            name="ck_image_jobs_status",
        ),
        sa.CheckConstraint("width BETWEEN 256 AND 1024", name="ck_image_jobs_width"),
        sa.CheckConstraint("height BETWEEN 256 AND 1024", name="ck_image_jobs_height"),
        sa.CheckConstraint("steps BETWEEN 1 AND 40", name="ck_image_jobs_steps"),
        sa.CheckConstraint("progress_percent BETWEEN 0 AND 100",
                           name="ck_image_jobs_progress"),
    )
    op.create_index("ix_image_jobs_owner_user_id", "image_jobs", ["owner_user_id"])
    op.create_index("ix_image_jobs_model_id", "image_jobs", ["model_id"])
    op.create_index("ix_image_jobs_status", "image_jobs", ["status"])
    op.create_index("ix_image_jobs_created_at", "image_jobs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_image_jobs_created_at", table_name="image_jobs")
    op.drop_index("ix_image_jobs_status", table_name="image_jobs")
    op.drop_index("ix_image_jobs_model_id", table_name="image_jobs")
    op.drop_index("ix_image_jobs_owner_user_id", table_name="image_jobs")
    op.drop_table("image_jobs")
    op.drop_index("ix_image_models_enabled", table_name="image_models")
    op.drop_index("ix_image_models_status", table_name="image_models")
    op.drop_table("image_models")
