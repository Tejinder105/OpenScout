"""Add weighted issue text search and HNSW vector indexes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import TSVECTOR

revision = "7d6a90d5b4e2"
down_revision = "9ab8f87d38c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "github_issues",
        sa.Column(
            "search_vector",
            TSVECTOR(),
            sa.Computed(
                "setweight(to_tsvector('pg_catalog.simple', coalesce(title, '')), 'A') || "
                "setweight(to_tsvector('pg_catalog.simple', coalesce(body, '')), 'B')",
                persisted=True,
            ),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_github_issues_search_vector",
        "github_issues",
        ["search_vector"],
        postgresql_using="gin",
    )
    op.create_index(
        "ix_github_issues_embedding_hnsw",
        "github_issues",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
        postgresql_where=sa.text("embedding IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_github_issues_embedding_hnsw", table_name="github_issues")
    op.drop_index("ix_github_issues_search_vector", table_name="github_issues")
    op.drop_column("github_issues", "search_vector")
