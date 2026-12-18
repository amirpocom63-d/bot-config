"""gift codes

Revision ID: b7c31d92af10
Revises: 5a15445678df
Create Date: 2026-12-18 17:05:00.000000

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'b7c31d92af10'
down_revision: Union[str, None] = '5a15445678df'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'gift_codes',
        sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
        sa.Column('code', sa.String(length=64), nullable=False),
        sa.Column('amount_toman', sa.BigInteger(), nullable=False),
        sa.Column('used_by', sa.BigInteger(), nullable=True),
        sa.Column('used_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_by', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('code', name='uq_gift_codes_code'),
    )
    with op.batch_alter_table('gift_codes', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_gift_codes_code'), ['code'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('gift_codes', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_gift_codes_code'))
    op.drop_table('gift_codes')
