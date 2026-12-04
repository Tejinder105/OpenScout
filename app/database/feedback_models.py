from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.connection import Base


class RecommendationRun(Base):
    __tablename__ = "recommendation_runs"
    __table_args__ = (
        Index("ix_recommendation_runs_user_created", "user_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    conversation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL")
    )
    request_id: Mapped[str] = mapped_column(String(64), unique=True)
    profile_version: Mapped[int] = mapped_column(Integer)
    ranking_method: Mapped[str] = mapped_column(String(32))
    model: Mapped[str | None] = mapped_column(String(160))
    config_version: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RecommendationItem(Base):
    __tablename__ = "recommendation_items"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "displayed_rank", name="uq_recommendation_item_rank"
        ),
        UniqueConstraint(
            "run_id", "github_issue_id", name="uq_recommendation_item_issue"
        ),
        CheckConstraint("displayed_rank > 0", name="ck_recommendation_item_rank"),
        CheckConstraint(
            "match_score BETWEEN 0 AND 100", name="ck_recommendation_item_score"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(
        ForeignKey("recommendation_runs.id", ondelete="CASCADE")
    )
    # Exposure history survives issue retention and synchronization.
    github_issue_id: Mapped[int] = mapped_column(BigInteger, index=True)
    displayed_rank: Mapped[int] = mapped_column(Integer)
    match_score: Mapped[float | None] = mapped_column(Float)
    issue_content_hash: Mapped[str] = mapped_column(String(64))
    verification_status: Mapped[str] = mapped_column(String(32))
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    snapshot: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RecommendationFeedback(Base):
    __tablename__ = "recommendation_feedback"
    __table_args__ = (
        UniqueConstraint(
            "recommendation_item_id", "slot", name="uq_recommendation_feedback_slot"
        ),
        Index("ix_recommendation_feedback_history", "user_id", "created_at", "id"),
        Index("ix_recommendation_feedback_user_type", "user_id", "feedback_type"),
        CheckConstraint(
            "(slot = 'explicit' AND feedback_type IN ('helpful','not_helpful','not_interested','too_difficult','too_easy','wrong_technology','already_unavailable')) OR "
            "(slot = feedback_type AND feedback_type IN ('viewed','opened_on_github','bookmarked') AND reason IS NULL AND comment IS NULL)",
            name="ck_recommendation_feedback_type",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recommendation_item_id: Mapped[UUID] = mapped_column(
        ForeignKey("recommendation_items.id", ondelete="CASCADE")
    )
    slot: Mapped[str] = mapped_column(String(24))
    feedback_type: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str | None] = mapped_column(String(80))
    comment: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
