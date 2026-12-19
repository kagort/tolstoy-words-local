"""Закрепление эпох за текстами и корпусами в основной и существующих личных схемах."""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def schemas():
    return ["public", *op.get_bind().scalars(sa.text(
        "SELECT nspname FROM pg_namespace WHERE nspname ~ '^account_data_[0-9a-f]{32}$'"
    ))]


def upgrade():
    for schema in schemas():
        op.create_table(
            "epoch_pins",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("year", sa.Integer(), nullable=False),
            sa.Column("layer", sa.Integer(), nullable=False),
            sa.Column("text_id", sa.Integer(), sa.ForeignKey(f"{schema}.texts.id", ondelete="CASCADE"), unique=True),
            sa.Column("corpus_id", sa.Integer(), sa.ForeignKey(f"{schema}.corpora.id", ondelete="CASCADE"), unique=True),
            schema=schema,
        )


def downgrade():
    for schema in schemas():
        op.drop_table("epoch_pins", schema=schema)
