"""multi-account: users, accounts, published_signals; account_id on per-account tables (existing rows -> account 1)

Revision ID: 0003
Revises: 0002
Create Date: 2026-10-24
"""
from alembic import op
import sqlalchemy as sa

from db.models import UTCDateTime

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None

ACCOUNT_TABLES = ('signals', 'orders', 'trades', 'equity_snapshots', 'mode_changes', 'audit_log', 'errors')


def upgrade() -> None:
    op.create_table(
        'users',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('email', sa.String(200), nullable=False, unique=True),
        sa.Column('name', sa.String(80), nullable=True),
        sa.Column('password_hash', sa.Text(), nullable=True),
        sa.Column('role', sa.String(10), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('access_until', UTCDateTime(), nullable=True),
        sa.Column('telegram_chat_id', sa.BigInteger(), nullable=True, unique=True),
        sa.Column('link_code', sa.String(40), nullable=True, unique=True),
    )
    op.create_index('ix_users_status', 'users', ['status'])
    op.create_table(
        'accounts',
        sa.Column('id', sa.Integer(), primary_key=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('user_id', sa.Integer(), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('label', sa.String(80), nullable=False),
        sa.Column('broker', sa.String(20), nullable=False),
        sa.Column('mt5_login', sa.BigInteger(), nullable=True),
        sa.Column('mt5_server', sa.String(80), nullable=True),
        sa.Column('secret_ref', sa.String(200), nullable=True),
        sa.Column('node', sa.String(40), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('risk_pct', sa.Float(), nullable=True),
        sa.Column('allow_live', sa.Boolean(), nullable=False),
        sa.Column('close_on_suspend', sa.Boolean(), nullable=False),
    )
    op.create_index('ix_accounts_user_id', 'accounts', ['user_id'])
    op.create_index('ix_accounts_status', 'accounts', ['status'])
    op.create_table(
        'published_signals',
        sa.Column('id', sa.String(16), primary_key=True),
        sa.Column('created_at', UTCDateTime(), nullable=False),
        sa.Column('strategy', sa.String(40), nullable=False),
        sa.Column('config_version', sa.Integer(), nullable=False),
        sa.Column('symbol', sa.String(20), nullable=False),
        sa.Column('timeframe', sa.String(4), nullable=False),
        sa.Column('bar_time', UTCDateTime(), nullable=False),
        sa.Column('side', sa.String(4), nullable=False),
        sa.Column('entry', sa.Float(), nullable=False),
        sa.Column('sl', sa.Float(), nullable=False),
        sa.Column('tp', sa.Float(), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('expires_at', UTCDateTime(), nullable=True),
    )
    op.create_index('ix_published_signals_created_at', 'published_signals', ['created_at'])
    op.create_index('ix_published_signals_symbol', 'published_signals', ['symbol'])

    # account 1 = the owner's own account (the single-owner setup keeps using it); first row of a new table
    op.execute("INSERT INTO accounts (created_at, label, broker, node, status, allow_live, close_on_suspend) "
               "VALUES (CURRENT_TIMESTAMP, 'owner', 'exness', 'local', 'active', false, false)")

    for table in ACCOUNT_TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(sa.Column('account_id', sa.Integer(), nullable=True))
            batch_op.create_index(f'ix_{table}_account_id', ['account_id'])
            batch_op.create_foreign_key(f'fk_{table}_account_id', 'accounts', ['account_id'], ['id'])
        op.execute(f"UPDATE {table} SET account_id = 1")
    with op.batch_alter_table('signals', schema=None) as batch_op:
        batch_op.add_column(sa.Column('published_id', sa.String(16), nullable=True))
        batch_op.create_index('ix_signals_published_id', ['published_id'])


def downgrade() -> None:
    with op.batch_alter_table('signals', schema=None) as batch_op:
        batch_op.drop_index('ix_signals_published_id')
        batch_op.drop_column('published_id')
    for table in ACCOUNT_TABLES:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_constraint(f'fk_{table}_account_id', type_='foreignkey')
            batch_op.drop_index(f'ix_{table}_account_id')
            batch_op.drop_column('account_id')
    op.drop_table('published_signals')
    op.drop_table('accounts')
    op.drop_table('users')
