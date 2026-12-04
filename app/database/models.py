from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column

from app.config import EMBEDDING_DIMENSION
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

    archived: Mapped[bool | None] = mapped_column(Boolean)
    private: Mapped[bool | None] = mapped_column(Boolean)
    has_issues: Mapped[bool | None] = mapped_column(Boolean)
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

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
        Index(
            "ix_github_issues_search_vector", "search_vector", postgresql_using="gin"
        ),
        Index(
            "ix_github_issues_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_where=text("embedding IS NOT NULL"),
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

    locked: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))

    verification: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))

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

    embedding: Mapped[list[float] | None] = mapped_column(
        Vector(EMBEDDING_DIMENSION),
        deferred=True,
    )
    embedding_model: Mapped[str | None] = mapped_column(String)
    embedding_content_hash: Mapped[str | None] = mapped_column(String(64))
    embedded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    search_vector: Mapped[str] = mapped_column(
        TSVECTOR,
        Computed(
            "setweight(to_tsvector('pg_catalog.simple', coalesce(title, '')), 'A') || "
            "setweight(to_tsvector('pg_catalog.simple', coalesce(body, '')), 'B')",
            persisted=True,
        ),
        deferred=True,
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
