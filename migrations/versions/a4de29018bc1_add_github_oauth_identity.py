"""Store the stable GitHub identity separately from the profile username."""

import sqlalchemy as sa
from alembic import op

revision = "a4de29018bc1"
down_revision = "ca927ff50e10"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("users", sa.Column("github_oauth_id", sa.BigInteger()))
    op.create_unique_constraint(
        "uq_users_github_oauth_id", "users", ["github_oauth_id"]
    )


def downgrade():
    op.drop_constraint("uq_users_github_oauth_id", "users", type_="unique")
    op.drop_column("users", "github_oauth_id")
