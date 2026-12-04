"""Persist recommendation exposures and authenticated feedback."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "ca927ff50e10"
down_revision = "be701f4c230a"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "recommendation_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
        ),
        sa.Column("request_id", sa.String(64), nullable=False, unique=True),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("ranking_method", sa.String(32), nullable=False),
        sa.Column("model", sa.String(160)),
        sa.Column("config_version", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_recommendation_runs_user_created",
        "recommendation_runs",
        ["user_id", "created_at"],
    )
    op.create_table(
        "recommendation_items",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "run_id",
            sa.Uuid(),
            sa.ForeignKey("recommendation_runs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("github_issue_id", sa.BigInteger(), nullable=False),
        sa.Column("displayed_rank", sa.Integer(), nullable=False),
        sa.Column("match_score", sa.Float()),
        sa.Column("issue_content_hash", sa.String(64), nullable=False),
        sa.Column("verification_status", sa.String(32), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "run_id", "displayed_rank", name="uq_recommendation_item_rank"
        ),
        sa.UniqueConstraint(
            "run_id", "github_issue_id", name="uq_recommendation_item_issue"
        ),
        sa.CheckConstraint("displayed_rank > 0", name="ck_recommendation_item_rank"),
        sa.CheckConstraint(
            "match_score BETWEEN 0 AND 100", name="ck_recommendation_item_score"
        ),
    )
    op.create_index(
        "ix_recommendation_items_github_issue_id",
        "recommendation_items",
        ["github_issue_id"],
    )
    op.create_table(
        "recommendation_feedback",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "recommendation_item_id",
            sa.Uuid(),
            sa.ForeignKey("recommendation_items.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("slot", sa.String(24), nullable=False),
        sa.Column("feedback_type", sa.String(24), nullable=False),
        sa.Column("reason", sa.String(80)),
        sa.Column("comment", sa.String(500)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "recommendation_item_id", "slot", name="uq_recommendation_feedback_slot"
        ),
        sa.CheckConstraint(
            "(slot = 'explicit' AND feedback_type IN ('helpful','not_helpful','not_interested','too_difficult','too_easy','wrong_technology','already_unavailable')) OR "
            "(slot = feedback_type AND feedback_type IN ('viewed','opened_on_github','bookmarked') AND reason IS NULL AND comment IS NULL)",
            name="ck_recommendation_feedback_type",
        ),
    )
    op.create_index(
        "ix_recommendation_feedback_history",
        "recommendation_feedback",
        ["user_id", "created_at", "id"],
    )
    op.create_index(
        "ix_recommendation_feedback_user_type",
        "recommendation_feedback",
        ["user_id", "feedback_type"],
    )


def downgrade():
    op.drop_table("recommendation_feedback")
    op.drop_table("recommendation_items")
    op.drop_table("recommendation_runs")
