"""Require approval for web registrations. Existing accounts keep access."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("accounts", sa.Column("pending", sa.Boolean(), nullable=False, server_default=sa.false()), schema="public")
    op.add_column("accounts", sa.Column("requested_at", sa.DateTime(timezone=True)), schema="public")


def downgrade():
    op.execute("DELETE FROM public.accounts WHERE pending")
    op.drop_column("accounts", "requested_at", schema="public")
    op.drop_column("accounts", "pending", schema="public")
