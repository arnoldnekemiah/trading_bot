"""users.telegram_code (FR-51): the Telegram link code gets its own column, so asking for one no longer cancels a
pending invite (or password-reset) link and a new invite link no longer cancels a Telegram code

Revision ID: 0007
Revises: 0006
Create Date: 2026-11-05
"""
from alembic import op
import sqlalchemy as sa

from db.models import UTCDateTime

revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.add_column(sa.Column('telegram_code', sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column('telegram_code_expires_at', UTCDateTime(), nullable=True))
        batch_op.create_unique_constraint('uq_users_telegram_code', ['telegram_code'])
    # a Telegram code waiting in the shared column moves to its own
    op.execute("UPDATE users SET telegram_code = link_code, telegram_code_expires_at = link_expires_at, "
               "link_code = NULL, link_expires_at = NULL WHERE link_code LIKE 't\\_%' ESCAPE '\\'")


def downgrade() -> None:
    with op.batch_alter_table('users', schema=None) as batch_op:
        batch_op.drop_constraint('uq_users_telegram_code', type_='unique')
        batch_op.drop_column('telegram_code_expires_at')
        batch_op.drop_column('telegram_code')
