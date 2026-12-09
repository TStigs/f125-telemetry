"""add_listener_settings

Revision ID: 003
Revises: 002
Create Date: 2026-12-08 14:58:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '003'
down_revision: Union[str, Sequence[str], None] = '002'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'listener_settings',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('udp_host', sa.String(length=64), nullable=False, server_default='0.0.0.0'),
        sa.Column('udp_port', sa.Integer(), nullable=False, server_default='20777'),
        sa.Column('allowed_sender_ip', sa.String(length=64), nullable=True),
        sa.Column('display_host_ip', sa.String(length=64), nullable=True),
        sa.Column('raw_capture_enabled', sa.Boolean(), nullable=False, server_default=sa.text('1')),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint('id = 1', name='ck_listener_settings_singleton'),
        sa.CheckConstraint('udp_port >= 1 AND udp_port <= 65535', name='ck_listener_settings_udp_port'),
        sa.PrimaryKeyConstraint('id'),
    )


def downgrade() -> None:
    op.drop_table('listener_settings')
