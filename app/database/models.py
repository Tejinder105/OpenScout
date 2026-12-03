from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    Index,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database.connection import Base


class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True
    )

    full_name: Mapped[str] = mapped_column(
        String(255), unique=True, nullable=False
    )

    description: Mapped[str | None] = mapped_column(Text)

    language: Mapped[str | None] = mapped_column(
        String(100), index=True
    )

    stars: Mapped[int] = mapped_column(
        Integer, default=0
    )

    html_url: Mapped[str] = mapped_column(Text)

    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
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

    id: Mapped[int] = mapped_column(
        BigInteger, primary_key=True
    )

    repository_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("repositories.id", ondelete="CASCADE"),
        index=True,
    )

    number: Mapped[int] = mapped_column(Integer)

    title: Mapped[str] = mapped_column(Text)

    body: Mapped[str] = mapped_column(
        Text, default=""
    )

    state: Mapped[str] = mapped_column(
        String(20), index=True
    )

    labels: Mapped[list[str]] = mapped_column(
        JSONB, default=list
    )

    assigned: Mapped[bool] = mapped_column(
        Boolean, default=False
    )

    comments: Mapped[int] = mapped_column(
        Integer, default=0
    )

    html_url: Mapped[str] = mapped_column(Text)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True)
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), index=True
    )

    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
    )