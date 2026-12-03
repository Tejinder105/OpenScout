"""Add issue embeddings.

Revision ID: 9ab8f87d38c1
Revises: d41c26d44af3
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "9ab8f87d38c1"
down_revision = "d41c26d44af3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.add_column("github_issues", sa.Column("embedding", Vector(384)))
    op.add_column("github_issues", sa.Column("embedding_model", sa.String()))
    op.add_column("github_issues", sa.Column("embedding_content_hash", sa.String(64)))
    op.add_column("github_issues", sa.Column("embedded_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("github_issues", "embedded_at")
    op.drop_column("github_issues", "embedding_content_hash")
    op.drop_column("github_issues", "embedding_model")
    op.drop_column("github_issues", "embedding")
