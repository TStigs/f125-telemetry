"""add_pit_wall_layouts

Revision ID: 002
Revises: 001
Create Date: 2026-12-01 18:36:00.000000
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '002'
down_revision: Union[str, Sequence[str], None] = '001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'pit_wall_layouts',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('slug', sa.String(length=80), nullable=False),
        sa.Column('name', sa.String(length=120), nullable=False),
        sa.Column('description', sa.Text(), nullable=True),
        sa.Column('fit_mode', sa.String(length=24), nullable=False, server_default='fit'),
        sa.Column('auto_switch_rule', sa.String(length=32), nullable=True),
        sa.Column('grid_cols', sa.Integer(), nullable=False, server_default='12'),
        sa.Column('grid_rows', sa.Integer(), nullable=False, server_default='8'),
        sa.Column('sort_order', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('is_builtin', sa.Boolean(), nullable=False, server_default=sa.text('0')),
        sa.Column('layout_json', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("fit_mode IN ('fit', 'scroll')", name='ck_pitwall_fit_mode'),
        sa.CheckConstraint('grid_cols >= 4 AND grid_cols <= 24', name='ck_pitwall_grid_cols'),
        sa.CheckConstraint('grid_rows >= 2 AND grid_rows <= 32', name='ck_pitwall_grid_rows'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('pit_wall_layouts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_pit_wall_layouts_slug'), ['slug'], unique=True)
        batch_op.create_index(batch_op.f('ix_pit_wall_layouts_sort_order'), ['sort_order'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('pit_wall_layouts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_pit_wall_layouts_sort_order'))
        batch_op.drop_index(batch_op.f('ix_pit_wall_layouts_slug'))
    op.drop_table('pit_wall_layouts')
