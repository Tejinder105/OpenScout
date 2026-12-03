"""Add authenticated profiles, conversations and preference provenance."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "2f0ca67d49bd"
down_revision = "7d6a90d5b4e2"
branch_labels = None
depends_on = None

COLLECTIONS = (
    "skills",
    "programming_languages",
    "frameworks",
    "interests",
    "learning_goals",
    "preferred_contribution_types",
    "required_languages",
    "required_labels",
    "required_repositories",
    "required_conditions",
    "excluded_technologies",
    "excluded_contribution_types",
    "excluded_labels",
    "excluded_languages",
    "excluded_repositories",
    "preferred_repositories",
    "additional_preferences",
)


def timestamp(name: str):
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def owner():
    return sa.Column(
        "user_id",
        sa.Uuid(),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )


def upgrade():
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("github_username", sa.String(39)),
        sa.Column("display_name", sa.String(100)),
        timestamp("created_at"),
        timestamp("last_active_at"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default="true"),
    )
    op.create_table(
        "user_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        owner(),
        timestamp("created_at"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_expires_at", "user_sessions", ["expires_at"])
    op.create_table(
        "developer_profiles",
        sa.Column("id", sa.Uuid(), primary_key=True),
        owner(),
        *(
            sa.Column(name, JSONB(), nullable=False, server_default="[]")
            for name in COLLECTIONS
        ),
        sa.Column("experience_level", sa.String(120)),
        sa.Column("preferred_difficulty", sa.String(120)),
        sa.Column("min_stars", sa.Integer()),
        sa.Column("profile_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("context_after", sa.DateTime(timezone=True)),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.UniqueConstraint("user_id"),
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), primary_key=True),
        owner(),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("summary", sa.Text()),
        sa.Column("summary_through_message_id", sa.BigInteger()),
        sa.Column("next_sequence", sa.Integer(), nullable=False, server_default="1"),
        timestamp("created_at"),
        timestamp("updated_at"),
        sa.Column("is_archived", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.create_index(
        "ix_conversations_user_activity",
        "conversations",
        ["user_id", "updated_at", "id"],
    )
    op.create_table(
        "chat_receipts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        owner(),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="SET NULL"),
        ),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("finished", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("response", JSONB(none_as_null=True)),
        timestamp("created_at"),
        sa.UniqueConstraint(
            "user_id", "idempotency_key", name="uq_chat_receipts_user_key"
        ),
    )
    op.create_index(
        "ix_chat_receipts_conversation_id", "chat_receipts", ["conversation_id"]
    )
    op.create_table(
        "conversation_messages",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("role", sa.String(9), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column(
            "request_id",
            sa.Uuid(),
            sa.ForeignKey("chat_receipts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        timestamp("created_at"),
        sa.UniqueConstraint(
            "conversation_id",
            "sequence_number",
            name="uq_conversation_message_sequence",
        ),
        sa.UniqueConstraint(
            "request_id", "role", name="uq_conversation_message_request_role"
        ),
        sa.CheckConstraint(
            "role IN ('user', 'assistant')", name="ck_conversation_message_role"
        ),
    )
    op.create_table(
        "preference_history",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        owner(),
        sa.Column("field_name", sa.String(45), nullable=False),
        sa.Column("operation", sa.String(10), nullable=False),
        sa.Column("previous_value", JSONB(none_as_null=True)),
        sa.Column("new_value", JSONB(none_as_null=True)),
        sa.Column(
            "source_message_id",
            sa.BigInteger(),
            sa.ForeignKey("conversation_messages.id", ondelete="SET NULL"),
        ),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        timestamp("created_at"),
    )
    op.create_index(
        "ix_preference_history_user_id", "preference_history", ["user_id", "id"]
    )
    op.create_index(
        "ix_preference_history_source_message_id",
        "preference_history",
        ["source_message_id"],
    )


def downgrade():
    for table in (
        "preference_history",
        "conversation_messages",
        "chat_receipts",
        "conversations",
        "developer_profiles",
        "user_sessions",
        "users",
    ):
        op.drop_table(table)
