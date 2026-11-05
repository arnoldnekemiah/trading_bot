"""trades execution quality (FR-46): exit slippage, send-to-fill latency, order attempts, MFE/MAE in R

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-05
"""
from alembic import op
import sqlalchemy as sa

revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None

COLUMNS = (('exit_slippage_points', sa.Float()), ('latency_ms', sa.Integer()), ('attempts', sa.Integer()),
           ('mfe_r', sa.Float()), ('mae_r', sa.Float()))


def upgrade() -> None:
    with op.batch_alter_table('trades', schema=None) as batch_op:
        for name, kind in COLUMNS:
            batch_op.add_column(sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('trades', schema=None) as batch_op:
        for name, _ in reversed(COLUMNS):
            batch_op.drop_column(name)
