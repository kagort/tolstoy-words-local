"""Карты в основной и существующих личных схемах."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def schemas():
    return ["public", *op.get_bind().scalars(sa.text(
        "SELECT nspname FROM pg_namespace WHERE nspname ~ '^account_data_[0-9a-f]{32}$'"
    ))]


def upgrade():
    for schema in schemas():
        op.create_table(
            "custom_maps",
            sa.Column("id", sa.String(32), primary_key=True),
            sa.Column("title", sa.String(120), nullable=False),
            sa.Column("mime", sa.String(16), nullable=False),
            sa.Column("image", sa.LargeBinary(), nullable=False),
            sa.Column("points", JSONB(), nullable=False),
            sa.Column("revision", sa.Integer(), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
            schema=schema,
        )
        op.create_table(
            "map_pins",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("map_id", sa.String(32), sa.ForeignKey(f"{schema}.custom_maps.id", ondelete="CASCADE"), nullable=False),
            sa.Column("text_id", sa.Integer(), sa.ForeignKey(f"{schema}.texts.id", ondelete="CASCADE"), unique=True),
            sa.Column("corpus_id", sa.Integer(), sa.ForeignKey(f"{schema}.corpora.id", ondelete="CASCADE"), unique=True),
            schema=schema,
        )


def downgrade():
    for schema in schemas():
        op.drop_table("map_pins", schema=schema)
        op.drop_table("custom_maps", schema=schema)
