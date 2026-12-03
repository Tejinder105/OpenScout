from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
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


class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

    full_name: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(Text)

    language: Mapped[str | None] = mapped_column(String(100), index=True)

    stars: Mapped[int] = mapped_column(Integer, default=0)

    html_url: Mapped[str] = mapped_column(Text)

    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    # Incremental synchronization checkpoint
    last_synced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


class GitHubIssue(Base):
    __tablename__ = "github_issues"

    __table_args__ = (
        UniqueConstraint(
            "repository_id",
            "number",
            name="uq_repository_issue_number",
        ),
        Index(
            "ix_issue_state_assigned",
            "state",
            "assigned",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)

    repository_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey(
            "repositories.id",
            ondelete="CASCADE",
        ),
        index=True,
    )

    number: Mapped[int] = mapped_column(Integer)

    title: Mapped[str] = mapped_column(Text)

    body: Mapped[str] = mapped_column(Text, default="")

    state: Mapped[str] = mapped_column(String(20), index=True)

    labels: Mapped[list[str]] = mapped_column(JSONB, default=list)

    assigned: Mapped[bool] = mapped_column(Boolean, default=False)

    comments: Mapped[int] = mapped_column(Integer, default=0)

    html_url: Mapped[str] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
    )

    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    # Used for embedding invalidation on Day 3
    content_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    last_accessed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        index=True,
    )


class SearchCache(Base):
    __tablename__ = "search_cache"

    cache_key: Mapped[str] = mapped_column(
        String(64),
        primary_key=True,
    )

    query: Mapped[str] = mapped_column(Text)

    issue_ids: Mapped[list[int]] = mapped_column(
        JSONB,
        default=list,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        index=True,
    )
