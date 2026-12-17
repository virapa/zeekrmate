"""Initial ZeekrMate schema compatible with TeslaMate + Zeekr extensions.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-15
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "settings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("unit_of_length", sa.String(length=8), nullable=False, server_default="km"),
        sa.Column("unit_of_temperature", sa.String(length=8), nullable=False, server_default="C"),
        sa.Column("unit_of_pressure", sa.String(length=8), nullable=False, server_default="bar"),
        sa.Column("preferred_range", sa.String(length=16), nullable=False, server_default="rated"),
        sa.Column("currency", sa.String(length=8), nullable=False, server_default="EUR"),
        sa.Column("base_url", sa.String(length=255), nullable=True),
        sa.Column("grafana_url", sa.String(length=255), nullable=True),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="es"),
        sa.Column("theme_mode", sa.String(length=16), nullable=False, server_default="system"),
        sa.Column("inserted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "car_settings",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("suspend_min", sa.Integer(), nullable=False, server_default="21"),
        sa.Column("suspend_after_idle_min", sa.Integer(), nullable=False, server_default="15"),
        sa.Column("req_not_unlocked", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("lfp_battery", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("usable_kwh_new", sa.Numeric(precision=6, scale=2), nullable=True),
        sa.Column("max_dc_charge_kw", sa.Integer(), nullable=False, server_default="400"),
        sa.Column("max_ac_charge_kw", sa.Integer(), nullable=False, server_default="22"),
        sa.Column("drive_side", sa.String(length=8), nullable=False, server_default="lhd"),
        sa.Column("poll_asleep_s", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("poll_online_s", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("poll_active_s", sa.Integer(), nullable=False, server_default="20"),
        sa.Column("preset_key", sa.String(length=32), nullable=False, server_default="zeekr_7x_lr"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "zeekr_accounts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("label", sa.String(length=120), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("country_code", sa.String(length=8), nullable=False, server_default="ES"),
        sa.Column("region_code", sa.String(length=16), nullable=True),
        sa.Column("encrypted_password", sa.Text(), nullable=False),
        sa.Column("encrypted_apk_secrets", sa.Text(), nullable=False),
        sa.Column("encrypted_session_json", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("api_requests_today", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("api_requests_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("inserted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("username"),
    )

    op.create_table(
        "cars",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("eid", sa.BigInteger(), nullable=True),
        sa.Column("vid", sa.BigInteger(), nullable=True),
        sa.Column("vin", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=True),
        sa.Column("model", sa.String(length=64), nullable=True),
        sa.Column("trim_badging", sa.String(length=64), nullable=True),
        sa.Column("marketing_name", sa.String(length=120), nullable=True),
        sa.Column("exterior_color", sa.String(length=64), nullable=True),
        sa.Column("efficiency", sa.Float(), nullable=True),
        sa.Column("display_priority", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("settings_id", sa.Integer(), nullable=False),
        sa.Column("account_id", sa.Integer(), nullable=True),
        sa.Column("inserted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["account_id"], ["zeekr_accounts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["settings_id"], ["car_settings.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("eid"),
        sa.UniqueConstraint("settings_id"),
        sa.UniqueConstraint("vid"),
        sa.UniqueConstraint("vin"),
    )

    op.create_table(
        "addresses",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("osm_id", sa.BigInteger(), nullable=True),
        sa.Column("osm_type", sa.String(length=32), nullable=True),
        sa.Column("latitude", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("longitude", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=True),
        sa.Column("house_number", sa.String(length=32), nullable=True),
        sa.Column("road", sa.String(length=255), nullable=True),
        sa.Column("neighbourhood", sa.String(length=255), nullable=True),
        sa.Column("city", sa.String(length=255), nullable=True),
        sa.Column("county", sa.String(length=255), nullable=True),
        sa.Column("postcode", sa.String(length=32), nullable=True),
        sa.Column("state", sa.String(length=255), nullable=True),
        sa.Column("state_district", sa.String(length=255), nullable=True),
        sa.Column("country", sa.String(length=255), nullable=True),
        sa.Column("raw", sa.JSON(), nullable=True),
        sa.Column("inserted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_addresses_osm_id_osm_type", "addresses", ["osm_id", "osm_type"], unique=True
    )

    op.create_table(
        "geofences",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("latitude", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("longitude", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("radius", sa.Integer(), nullable=False, server_default="50"),
        sa.Column("billing_type", sa.String(length=16), nullable=False, server_default="per_kwh"),
        sa.Column("cost_per_unit", sa.Numeric(precision=8, scale=4), nullable=True),
        sa.Column("session_fee", sa.Numeric(precision=8, scale=4), nullable=True),
        sa.Column("inserted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "drives",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("car_id", sa.Integer(), nullable=False),
        sa.Column("start_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outside_temp_avg", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("inside_temp_avg", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("speed_max", sa.Integer(), nullable=True),
        sa.Column("avg_speed_kmh", sa.Float(), nullable=True),
        sa.Column("power_max", sa.Integer(), nullable=True),
        sa.Column("power_min", sa.Integer(), nullable=True),
        sa.Column("start_ideal_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("end_ideal_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("start_rated_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("end_rated_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("start_km", sa.Float(), nullable=True),
        sa.Column("end_km", sa.Float(), nullable=True),
        sa.Column("distance", sa.Float(), nullable=True),
        sa.Column("duration_min", sa.Integer(), nullable=True),
        sa.Column("ascent", sa.Integer(), nullable=True),
        sa.Column("descent", sa.Integer(), nullable=True),
        sa.Column("start_position_id", sa.Integer(), nullable=True),
        sa.Column("end_position_id", sa.Integer(), nullable=True),
        sa.Column("start_address_id", sa.Integer(), nullable=True),
        sa.Column("end_address_id", sa.Integer(), nullable=True),
        sa.Column("start_geofence_id", sa.Integer(), nullable=True),
        sa.Column("end_geofence_id", sa.Integer(), nullable=True),
        sa.Column("zeekr_trip_id", sa.BigInteger(), nullable=True),
        sa.Column("zeekr_report_time", sa.BigInteger(), nullable=True),
        sa.Column("consumption_kwh_per_100km", sa.Float(), nullable=True),
        sa.Column("regeneration_wh", sa.Float(), nullable=True),
        sa.Column("source", sa.String(length=24), nullable=False, server_default="live"),
        sa.ForeignKeyConstraint(["car_id"], ["cars.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["end_address_id"], ["addresses.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["end_geofence_id"], ["geofences.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["start_address_id"], ["addresses.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["start_geofence_id"], ["geofences.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_drives_car_start_date", "drives", ["car_id", "start_date"])
    op.create_index(
        "uq_drives_car_zeekr_trip",
        "drives",
        ["car_id", "zeekr_trip_id"],
        unique=True,
        postgresql_where=sa.text("zeekr_trip_id IS NOT NULL"),
        sqlite_where=sa.text("zeekr_trip_id IS NOT NULL"),
    )

    op.create_table(
        "positions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("car_id", sa.Integer(), nullable=False),
        sa.Column("drive_id", sa.Integer(), nullable=True),
        sa.Column("date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("latitude", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("longitude", sa.Numeric(precision=9, scale=6), nullable=False),
        sa.Column("elevation", sa.Integer(), nullable=True),
        sa.Column("speed", sa.Integer(), nullable=True),
        sa.Column("power", sa.Integer(), nullable=True),
        sa.Column("odometer", sa.Float(), nullable=True),
        sa.Column("ideal_battery_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("est_battery_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("rated_battery_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("projected_100_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("battery_level", sa.Integer(), nullable=True),
        sa.Column("usable_battery_level", sa.Integer(), nullable=True),
        sa.Column("outside_temp", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("inside_temp", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("is_climate_on", sa.Boolean(), nullable=True),
        sa.Column("tpms_pressure_fl", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("tpms_pressure_fr", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("tpms_pressure_rl", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("tpms_pressure_rr", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("tpms_temp_fl", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("tpms_temp_fr", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("tpms_temp_rl", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("tpms_temp_rr", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("aux_battery_voltage", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("usage_mode", sa.String(length=16), nullable=True),
        sa.Column("engine_status", sa.String(length=32), nullable=True),
        sa.ForeignKeyConstraint(["car_id"], ["cars.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["drive_id"], ["drives.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_positions_car_date", "positions", ["car_id", "date"])
    op.create_index("ix_positions_drive_date", "positions", ["drive_id", "date"])

    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("drives") as batch_op:
            batch_op.create_foreign_key(
                "fk_drives_start_pos",
                "positions",
                ["start_position_id"],
                ["id"],
                ondelete="SET NULL",
            )
            batch_op.create_foreign_key(
                "fk_drives_end_pos",
                "positions",
                ["end_position_id"],
                ["id"],
                ondelete="SET NULL",
            )
    else:
        op.create_foreign_key(
            "fk_drives_start_pos",
            "drives",
            "positions",
            ["start_position_id"],
            ["id"],
            ondelete="SET NULL",
        )
        op.create_foreign_key(
            "fk_drives_end_pos",
            "drives",
            "positions",
            ["end_position_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "charging_processes",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("car_id", sa.Integer(), nullable=False),
        sa.Column("position_id", sa.Integer(), nullable=True),
        sa.Column("address_id", sa.Integer(), nullable=True),
        sa.Column("geofence_id", sa.Integer(), nullable=True),
        sa.Column("start_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("charge_energy_added", sa.Numeric(precision=8, scale=3), nullable=True),
        sa.Column("charge_energy_used", sa.Numeric(precision=8, scale=3), nullable=True),
        sa.Column("start_ideal_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("end_ideal_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("start_rated_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("end_rated_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("start_battery_level", sa.Integer(), nullable=True),
        sa.Column("end_battery_level", sa.Integer(), nullable=True),
        sa.Column("duration_min", sa.Integer(), nullable=True),
        sa.Column("outside_temp_avg", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("cost", sa.Numeric(precision=8, scale=2), nullable=True),
        sa.Column("cost_manual", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.ForeignKeyConstraint(["address_id"], ["addresses.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["car_id"], ["cars.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["geofence_id"], ["geofences.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["position_id"], ["positions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_charging_processes_car_start", "charging_processes", ["car_id", "start_date"]
    )

    op.create_table(
        "charges",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("charging_process_id", sa.Integer(), nullable=False),
        sa.Column("date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("battery_level", sa.Integer(), nullable=True),
        sa.Column("usable_battery_level", sa.Integer(), nullable=True),
        sa.Column(
            "charge_energy_added",
            sa.Numeric(precision=8, scale=3),
            nullable=False,
            server_default="0.000",
        ),
        sa.Column("charger_actual_current", sa.Float(), nullable=True),
        sa.Column("charger_phases", sa.Integer(), nullable=True),
        sa.Column("charger_power", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("charger_voltage", sa.Float(), nullable=True),
        sa.Column("fast_charger_present", sa.Boolean(), nullable=True),
        sa.Column("ideal_battery_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("rated_battery_range_km", sa.Numeric(precision=7, scale=2), nullable=True),
        sa.Column("outside_temp", sa.Numeric(precision=5, scale=2), nullable=True),
        sa.Column("raw_charger_state", sa.String(length=16), nullable=True),
        sa.ForeignKeyConstraint(
            ["charging_process_id"], ["charging_processes.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_charges_process_date", "charges", ["charging_process_id", "date"])

    op.create_table(
        "states",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("car_id", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(length=24), nullable=False),
        sa.Column("start_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_date", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("end_date IS NULL OR end_date >= start_date", name="positive_duration"),
        sa.ForeignKeyConstraint(["car_id"], ["cars.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "states_car_id__end_date_IS_NULL_index",
        "states",
        ["car_id"],
        unique=True,
        postgresql_where=sa.text("end_date IS NULL"),
        sqlite_where=sa.text("end_date IS NULL"),
    )
    op.create_index("ix_states_car_start", "states", ["car_id", "start_date"])

    if bind.dialect.name == "postgresql":
        op.execute(
            """
            CREATE OR REPLACE FUNCTION convert_km(val numeric, unit text) RETURNS numeric AS $$
              SELECT CASE WHEN unit = 'mi' THEN ROUND((val / 1.60934)::numeric, 2) ELSE val END;
            $$ LANGUAGE SQL IMMUTABLE;
            """
        )
        op.execute(
            """
            CREATE OR REPLACE FUNCTION convert_celsius(val numeric, unit text)
            RETURNS numeric AS $$
              SELECT CASE
                WHEN unit = 'F' THEN ROUND(((val * 9.0 / 5.0) + 32.0)::numeric, 2)
                ELSE val
              END;
            $$ LANGUAGE SQL IMMUTABLE;
            """
        )

    op.execute(
        """
        INSERT INTO settings (
            unit_of_length, unit_of_temperature, unit_of_pressure,
            preferred_range, currency, language, theme_mode,
            inserted_at, updated_at
        )
        VALUES (
            'km', 'C', 'bar', 'rated', 'EUR', 'es', 'system',
            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        )
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP FUNCTION IF EXISTS convert_celsius(numeric, text)")
        op.execute("DROP FUNCTION IF EXISTS convert_km(numeric, text)")
    op.drop_table("states")
    op.drop_table("charges")
    op.drop_table("charging_processes")
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("drives") as batch_op:
            batch_op.drop_constraint("fk_drives_end_pos", type_="foreignkey")
            batch_op.drop_constraint("fk_drives_start_pos", type_="foreignkey")
    else:
        op.drop_constraint("fk_drives_end_pos", "drives", type_="foreignkey")
        op.drop_constraint("fk_drives_start_pos", "drives", type_="foreignkey")
    op.drop_table("positions")
    op.drop_table("drives")
    op.drop_table("geofences")
    op.drop_table("addresses")
    op.drop_table("cars")
    op.drop_table("zeekr_accounts")
    op.drop_table("car_settings")
    op.drop_table("settings")
