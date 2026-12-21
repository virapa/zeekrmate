"""Add GeoFence time-of-use tariff rules and holiday calendar tables.

Revision ID: 0004_geofence_tou_tariffs
Revises: 0003_db_indexes_and_types
Create Date: 2026-12-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_geofence_tou_tariffs"
down_revision = "0003_db_indexes_and_types"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "geofences",
        sa.Column("tariff_mode", sa.String(length=16), server_default="flat", nullable=False),
    )
    op.add_column(
        "geofences",
        sa.Column("timezone", sa.String(length=64), nullable=True),
    )

    op.create_table(
        "geofence_tariff_rules",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("geofence_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column(
            "days_of_week",
            sa.String(length=32),
            server_default="0,1,2,3,4,5,6,holiday",
            nullable=False,
        ),
        sa.Column(
            "months",
            sa.String(length=32),
            server_default="1,2,3,4,5,6,7,8,9,10,11,12",
            nullable=False,
        ),
        sa.Column("start_minute", sa.Integer(), nullable=False),
        sa.Column("end_minute", sa.Integer(), nullable=False),
        sa.Column("cost_per_unit", sa.Numeric(precision=8, scale=4), nullable=False),
        sa.Column("priority", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint(
            "start_minute >= 0 AND start_minute < 1440", name="ck_tariff_start_minute"
        ),
        sa.CheckConstraint(
            "end_minute > start_minute AND end_minute <= 1440", name="ck_tariff_end_minute"
        ),
        sa.ForeignKeyConstraint(["geofence_id"], ["geofences.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geofence_tariff_rules_geofence_id",
        "geofence_tariff_rules",
        ["geofence_id"],
    )

    op.create_table(
        "geofence_holidays",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("geofence_id", sa.Integer(), nullable=False),
        sa.Column("holiday_date", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=80), server_default="", nullable=False),
        sa.ForeignKeyConstraint(["geofence_id"], ["geofences.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_geofence_holidays_geofence_date",
        "geofence_holidays",
        ["geofence_id", "holiday_date"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_geofence_holidays_geofence_date", table_name="geofence_holidays")
    op.drop_table("geofence_holidays")
    op.drop_index("ix_geofence_tariff_rules_geofence_id", table_name="geofence_tariff_rules")
    op.drop_table("geofence_tariff_rules")
    op.drop_column("geofences", "timezone")
    op.drop_column("geofences", "tariff_mode")
