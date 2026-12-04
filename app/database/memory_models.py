from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.connection import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    github_username: Mapped[str | None] = mapped_column(String(39))
    github_oauth_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    display_name: Mapped[str | None] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_active_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")


class UserSession(Base):
    __tablename__ = "user_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class DeveloperProfile(Base):
    __tablename__ = "developer_profiles"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    skills: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    programming_languages: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    frameworks: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    experience_level: Mapped[str | None] = mapped_column(String(120))
    interests: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    learning_goals: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    preferred_contribution_types: Mapped[list[str]] = mapped_column(
        JSONB, server_default="[]"
    )
    preferred_difficulty: Mapped[str | None] = mapped_column(String(120))
    required_languages: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    required_labels: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    required_repositories: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    required_conditions: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    min_stars: Mapped[int | None]
    excluded_technologies: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    excluded_contribution_types: Mapped[list[str]] = mapped_column(
        JSONB, server_default="[]"
    )
    excluded_labels: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    excluded_languages: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    excluded_repositories: Mapped[list[str]] = mapped_column(JSONB, server_default="[]")
    preferred_repositories: Mapped[list[str]] = mapped_column(
        JSONB, server_default="[]"
    )
    additional_preferences: Mapped[list[str]] = mapped_column(
        JSONB, server_default="[]"
    )
    profile_version: Mapped[int] = mapped_column(Integer, server_default="1")
    # Older history stays readable but cannot repopulate erased preferences in the model.
    context_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (
        Index("ix_conversations_user_activity", "user_id", "updated_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))
    summary: Mapped[str | None] = mapped_column(Text)
    summary_through_message_id: Mapped[int | None] = mapped_column(BigInteger)
    next_sequence: Mapped[int] = mapped_column(Integer, server_default="1")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, server_default="false")


class ChatReceipt(Base):
    __tablename__ = "chat_receipts"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "idempotency_key", name="uq_chat_receipts_user_key"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), index=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(128))
    fingerprint: Mapped[str] = mapped_column(String(64))
    finished: Mapped[bool] = mapped_column(Boolean, server_default="false")
    response: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class ConversationMessage(Base):
    __tablename__ = "conversation_messages"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "sequence_number",
            name="uq_conversation_message_sequence",
        ),
        UniqueConstraint(
            "request_id", "role", name="uq_conversation_message_request_role"
        ),
        CheckConstraint(
            "role IN ('user', 'assistant')", name="ck_conversation_message_role"
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE")
    )
    role: Mapped[str] = mapped_column(String(9))
    content: Mapped[str] = mapped_column(Text)
    sequence_number: Mapped[int] = mapped_column(Integer)
    request_id: Mapped[UUID] = mapped_column(
        ForeignKey("chat_receipts.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class PreferenceHistory(Base):
    __tablename__ = "preference_history"
    __table_args__ = (Index("ix_preference_history_user_id", "user_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    field_name: Mapped[str] = mapped_column(String(45))
    operation: Mapped[str] = mapped_column(String(10))
    previous_value: Mapped[list | str | int | None] = mapped_column(
        JSONB(none_as_null=True)
    )
    new_value: Mapped[list | str | int | None] = mapped_column(JSONB(none_as_null=True))
    source_message_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversation_messages.id", ondelete="SET NULL"), index=True
    )
    profile_version: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
