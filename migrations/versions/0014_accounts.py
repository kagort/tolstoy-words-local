"""Registered accounts."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "accounts",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("username", sa.String(60), nullable=False),
        sa.Column("login_key", sa.String(255), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(192), nullable=False),
        schema="public",
    )


def downgrade():
    op.drop_table("accounts", schema="public")
