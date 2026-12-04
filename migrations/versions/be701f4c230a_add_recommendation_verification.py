"""Persist verification snapshots and repository eligibility metadata."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "be701f4c230a"
down_revision = "2f0ca67d49bd"
branch_labels = None
depends_on = None


def upgrade():
    for name in ("archived", "private", "has_issues"):
        op.add_column("repositories", sa.Column(name, sa.Boolean()))
    op.add_column("repositories", sa.Column("pushed_at", sa.DateTime(timezone=True)))
    op.add_column(
        "github_issues",
        sa.Column("locked", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("github_issues", sa.Column("verification", postgresql.JSONB()))


def downgrade():
    op.drop_column("github_issues", "verification")
    op.drop_column("github_issues", "locked")
    for name in ("pushed_at", "has_issues", "private", "archived"):
        op.drop_column("repositories", name)
