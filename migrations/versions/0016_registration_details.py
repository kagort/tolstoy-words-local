"""Keep review details separate from credentials and consent records."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("accounts", sa.Column("consent_record", sa.JSON()), schema="public")
    op.create_table(
        "registration_details",
        sa.Column("account_id", sa.String(32), sa.ForeignKey("public.accounts.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("full_name", sa.String(160), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("organization", sa.String(200), nullable=False),
        sa.Column("interests", sa.String(500), nullable=False),
        schema="public",
    )


def downgrade():
    op.drop_table("registration_details", schema="public")
    op.drop_column("accounts", "consent_record", schema="public")
