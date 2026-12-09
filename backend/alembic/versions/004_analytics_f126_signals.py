"""analytics_f126_signals

Revision ID: 004
Revises: 003
Create Date: 2026-12-08 16:30:00.000000
"""
from __future__ import annotations

import os
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = '004'
down_revision: Union[str, Sequence[str], None] = '003'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('sessions', sa.Column('pit_stop_window_ideal_lap', sa.Integer(), nullable=True))
    op.add_column('sessions', sa.Column('pit_stop_window_latest_lap', sa.Integer(), nullable=True))
    op.add_column('sessions', sa.Column('active_aero_zones_json', sa.Text(), nullable=True))

    op.add_column('telemetry_frames', sa.Column('ers_deploy_mode', sa.Integer(), nullable=True))
    op.add_column('telemetry_frames', sa.Column('engine_power_mguk_kw', sa.Float(), nullable=True))
    op.add_column('telemetry_frames', sa.Column('engine_power_ice_kw', sa.Float(), nullable=True))

    # Normalize legacy absolute raw_capture_path values to portable basenames
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT id, raw_capture_path FROM sessions "
            "WHERE raw_capture_path IS NOT NULL AND raw_capture_path != ''"
        )
    ).fetchall()
    for sess_id, raw_path in rows:
        normalized = raw_path.replace("\\", "/")
        basename = os.path.basename(normalized)
        if basename and basename != raw_path:
            bind.execute(
                sa.text("UPDATE sessions SET raw_capture_path = :bn WHERE id = :sid"),
                {"bn": basename, "sid": sess_id},
            )


def downgrade() -> None:
    op.drop_column('telemetry_frames', 'engine_power_ice_kw')
    op.drop_column('telemetry_frames', 'engine_power_mguk_kw')
    op.drop_column('telemetry_frames', 'ers_deploy_mode')

    op.drop_column('sessions', 'active_aero_zones_json')
    op.drop_column('sessions', 'pit_stop_window_latest_lap')
    op.drop_column('sessions', 'pit_stop_window_ideal_lap')
