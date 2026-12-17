"""Add FK/spatial/partial indexes, duration checks, JSONB, and BIGINT time-series IDs.

Revision ID: 0003_db_indexes_and_types
Revises: 0002_web_users
Create Date: 2026-12-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0003_db_indexes_and_types"
down_revision = "0002_web_users"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    if is_pg:
        op.alter_column(
            "positions",
            "id",
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=False,
        )
        op.alter_column(
            "charges",
            "id",
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=False,
        )
        op.alter_column(
            "drives",
            "start_position_id",
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=True,
        )
        op.alter_column(
            "drives",
            "end_position_id",
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=True,
        )
        op.alter_column(
            "charging_processes",
            "position_id",
            existing_type=sa.Integer(),
            type_=sa.BigInteger(),
            existing_nullable=True,
        )
        op.alter_column(
            "addresses",
            "raw",
            existing_type=sa.JSON(),
            type_=postgresql.JSONB(),
            existing_nullable=True,
            postgresql_using="raw::jsonb",
        )
        op.create_check_constraint(
            "drives_positive_duration",
            "drives",
            "end_date IS NULL OR end_date >= start_date",
        )
        op.create_check_constraint(
            "charging_processes_positive_duration",
            "charging_processes",
            "end_date IS NULL OR end_date >= start_date",
        )
    else:
        with op.batch_alter_table("drives") as batch_op:
            batch_op.create_check_constraint(
                "drives_positive_duration",
                "end_date IS NULL OR end_date >= start_date",
            )
        with op.batch_alter_table("charging_processes") as batch_op:
            batch_op.create_check_constraint(
                "charging_processes_positive_duration",
                "end_date IS NULL OR end_date >= start_date",
            )

    op.create_index("ix_cars_account_id", "cars", ["account_id"])
    op.create_index("ix_addresses_lat_lon", "addresses", ["latitude", "longitude"])

    op.create_index(
        "uq_drives_car_open",
        "drives",
        ["car_id"],
        unique=True,
        postgresql_where=sa.text("end_date IS NULL"),
        sqlite_where=sa.text("end_date IS NULL"),
    )
    op.create_index("ix_drives_start_position_id", "drives", ["start_position_id"])
    op.create_index("ix_drives_end_position_id", "drives", ["end_position_id"])
    op.create_index("ix_drives_start_address_id", "drives", ["start_address_id"])
    op.create_index("ix_drives_end_address_id", "drives", ["end_address_id"])
    op.create_index("ix_drives_start_geofence_id", "drives", ["start_geofence_id"])
    op.create_index("ix_drives_end_geofence_id", "drives", ["end_geofence_id"])

    op.create_index(
        "uq_charging_processes_car_open",
        "charging_processes",
        ["car_id"],
        unique=True,
        postgresql_where=sa.text("end_date IS NULL"),
        sqlite_where=sa.text("end_date IS NULL"),
    )
    op.create_index("ix_charging_processes_position_id", "charging_processes", ["position_id"])
    op.create_index("ix_charging_processes_address_id", "charging_processes", ["address_id"])
    op.create_index("ix_charging_processes_geofence_id", "charging_processes", ["geofence_id"])


def downgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    op.drop_index("ix_charging_processes_geofence_id", table_name="charging_processes")
    op.drop_index("ix_charging_processes_address_id", table_name="charging_processes")
    op.drop_index("ix_charging_processes_position_id", table_name="charging_processes")
    op.drop_index("uq_charging_processes_car_open", table_name="charging_processes")

    op.drop_index("ix_drives_end_geofence_id", table_name="drives")
    op.drop_index("ix_drives_start_geofence_id", table_name="drives")
    op.drop_index("ix_drives_end_address_id", table_name="drives")
    op.drop_index("ix_drives_start_address_id", table_name="drives")
    op.drop_index("ix_drives_end_position_id", table_name="drives")
    op.drop_index("ix_drives_start_position_id", table_name="drives")
    op.drop_index("uq_drives_car_open", table_name="drives")

    op.drop_index("ix_addresses_lat_lon", table_name="addresses")
    op.drop_index("ix_cars_account_id", table_name="cars")

    if is_pg:
        op.drop_constraint(
            "charging_processes_positive_duration", "charging_processes", type_="check"
        )
        op.drop_constraint("drives_positive_duration", "drives", type_="check")
        op.alter_column(
            "addresses",
            "raw",
            existing_type=postgresql.JSONB(),
            type_=sa.JSON(),
            existing_nullable=True,
            postgresql_using="raw::json",
        )
        op.alter_column(
            "charging_processes",
            "position_id",
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=True,
        )
        op.alter_column(
            "drives",
            "end_position_id",
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=True,
        )
        op.alter_column(
            "drives",
            "start_position_id",
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=True,
        )
        op.alter_column(
            "charges",
            "id",
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=False,
        )
        op.alter_column(
            "positions",
            "id",
            existing_type=sa.BigInteger(),
            type_=sa.Integer(),
            existing_nullable=False,
        )
    else:
        with op.batch_alter_table("charging_processes") as batch_op:
            batch_op.drop_constraint("charging_processes_positive_duration", type_="check")
        with op.batch_alter_table("drives") as batch_op:
            batch_op.drop_constraint("drives_positive_duration", type_="check")
