"""users and access: one-time link expiry and last login on users; account_secrets (sealed MT5 passwords);
auth_factors (TOTP second factor and recovery codes)

Revision ID: 0004
Revises: 0003
Create Date: 2026-10-30
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from db.models import UTCDateTime

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('link_expires_at', UTCDateTime(), nullable=True))
        batch_op.add_column(sa.Column('last_login_at', UTCDateTime(), nullable=True))
    op.create_table(
        'account_secrets',
        sa.Column('account_id', sa.Integer(), sa.ForeignKey('accounts.id'), primary_key=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('key_id', sa.String(16), nullable=False),
        sa.Column('sealed', sa.Text(), nullable=False),
    )
    op.create_table(
        'auth_factors',
        sa.Column('principal', sa.String(40), primary_key=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('secret_enc', sa.Text(), nullable=False),
        sa.Column('enabled_at', UTCDateTime(), nullable=True),
        sa.Column('last_step', sa.BigInteger(), nullable=True),
        sa.Column('recovery', sa.JSON().with_variant(JSONB(), 'postgresql'), nullable=False),
    )


def downgrade() -> None:
    op.drop_table('auth_factors')
    op.drop_table('account_secrets')
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_column('last_login_at')
        batch_op.drop_column('link_expires_at')
