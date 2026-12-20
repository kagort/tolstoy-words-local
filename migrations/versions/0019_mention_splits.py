"""Разделение упоминаний по контексту."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def schemas():
    return ["public", *op.get_bind().scalars(sa.text(
        "SELECT nspname FROM pg_namespace WHERE nspname ~ '^account_data_[0-9a-f]{32}$'"
    ))]


def upgrade():
    for schema in schemas():
        op.create_table(
            "mention_splits",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("group_id", sa.String(32), nullable=False, index=True),
            sa.Column("text_id", sa.Integer(), sa.ForeignKey(f"{schema}.texts.id", ondelete="CASCADE"), nullable=False, index=True),
            sa.Column("entity_id", sa.BigInteger(), sa.ForeignKey(f"{schema}.entities.id", ondelete="SET NULL"), unique=True),
            sa.Column("sentence_idx", sa.Integer(), nullable=False),
            sa.Column("context", sa.Text(), nullable=False),
            sa.Column("start_char", sa.Integer(), nullable=False),
            sa.Column("end_char", sa.Integer(), nullable=False),
            sa.Column("original", sa.Text(), nullable=False),
            sa.Column("original_type", sa.String(8), nullable=False),
            sa.Column("source", sa.Text(), nullable=False),
            sa.Column("name", sa.Text(), nullable=False),
            sa.Column("label", sa.Text(), nullable=False, index=True),
            sa.Column("etype", sa.String(8), nullable=False),
            schema=schema,
        )


def downgrade():
    for schema in schemas():
        op.execute(f'UPDATE "{schema}".entities e SET norm=m.original, etype=m.original_type '
                   f'FROM "{schema}".mention_splits m WHERE e.id=m.entity_id')
        op.drop_table("mention_splits", schema=schema)
