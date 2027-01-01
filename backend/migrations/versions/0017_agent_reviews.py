"""Persist administrator agent reviews pinned to immutable commits.

Revision ID: 0017_agent_reviews
Revises: 0016_audit_events
Create Date: 2027-01-01
"""
from alembic import op
import sqlalchemy as sa

revision = "0017_agent_reviews"
down_revision = "0016_audit_events"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("repository", sa.String(201), nullable=False),
        sa.Column("commit_sha", sa.String(40), nullable=False),
        sa.Column("decision", sa.String(32), nullable=False, server_default="review_required"),
        sa.Column("license_id", sa.String(120), nullable=False, server_default="NO_DECLARED_LICENSE"),
        sa.Column("review_notes", sa.Text(), nullable=False, server_default=""),
        sa.Column("metadata_json", sa.Text(), nullable=False, server_default="{}"),
        sa.Column("reviewer_user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint("repository", "commit_sha", name="uq_agent_review_repository_commit"),
    )
    op.create_index("ix_agent_reviews_repository", "agent_reviews", ["repository"])
    op.create_index("ix_agent_reviews_decision", "agent_reviews", ["decision"])
    op.create_index("ix_agent_reviews_reviewer_user_id", "agent_reviews", ["reviewer_user_id"])


def downgrade() -> None:
    op.drop_index("ix_agent_reviews_reviewer_user_id", table_name="agent_reviews")
    op.drop_index("ix_agent_reviews_decision", table_name="agent_reviews")
    op.drop_index("ix_agent_reviews_repository", table_name="agent_reviews")
    op.drop_table("agent_reviews")
