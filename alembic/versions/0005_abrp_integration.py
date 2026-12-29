"""Add per-vehicle ABRP live telemetry configuration columns to car_settings.

Revision ID: 0005_abrp_integration
Revises: 0004_geofence_tou_tariffs
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0005_abrp_integration"
down_revision = "0004_geofence_tou_tariffs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "car_settings",
        sa.Column("abrp_enabled", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.add_column(
        "car_settings",
        sa.Column("encrypted_abrp_token", sa.Text(), nullable=True),
    )
    op.add_column(
        "car_settings",
        sa.Column("abrp_send_location", sa.Boolean(), server_default=sa.true(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("car_settings", "abrp_send_location")
    op.drop_column("car_settings", "encrypted_abrp_token")
    op.drop_column("car_settings", "abrp_enabled")
