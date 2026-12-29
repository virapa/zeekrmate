"""SQLAlchemy 2.0 ORM models compatible with TeslaMate schema + Zeekr extensions."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base

PKBigInt = BigInteger().with_variant(Integer(), "sqlite")


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


def as_utc(dt: datetime) -> datetime:
    """Normalize naive datetimes (e.g. SQLite) or offset-aware datetimes to UTC."""
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


class GlobalSettings(Base):
    """Global ZeekrMate settings (single row id=1)."""

    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    unit_of_length: Mapped[str] = mapped_column(String(8), default="km", nullable=False)
    unit_of_temperature: Mapped[str] = mapped_column(String(8), default="C", nullable=False)
    unit_of_pressure: Mapped[str] = mapped_column(String(8), default="bar", nullable=False)
    preferred_range: Mapped[str] = mapped_column(String(16), default="rated", nullable=False)
    currency: Mapped[str] = mapped_column(String(8), default="EUR", nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    grafana_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    language: Mapped[str] = mapped_column(String(16), default="es", nullable=False)
    theme_mode: Mapped[str] = mapped_column(String(16), default="system", nullable=False)
    inserted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class CarSettings(Base):
    """Per-vehicle logger, battery, and polling configuration."""

    __tablename__ = "car_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    suspend_min: Mapped[int] = mapped_column(Integer, default=21, nullable=False)
    suspend_after_idle_min: Mapped[int] = mapped_column(Integer, default=15, nullable=False)
    req_not_unlocked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    lfp_battery: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    usable_kwh_new: Mapped[Decimal | None] = mapped_column(
        Numeric(6, 2), default=Decimal("94.00"), nullable=True
    )
    max_dc_charge_kw: Mapped[int] = mapped_column(Integer, default=400, nullable=False)
    max_ac_charge_kw: Mapped[int] = mapped_column(Integer, default=22, nullable=False)
    drive_side: Mapped[str] = mapped_column(String(8), default="lhd", nullable=False)
    poll_asleep_s: Mapped[int] = mapped_column(Integer, default=300, nullable=False)
    poll_online_s: Mapped[int] = mapped_column(Integer, default=60, nullable=False)
    poll_active_s: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    preset_key: Mapped[str] = mapped_column(String(32), default="zeekr_7x_lr", nullable=False)
    abrp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    encrypted_abrp_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    abrp_send_location: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    abrp_idle_only_on_change: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    car: Mapped[Car | None] = relationship(back_populates="settings", uselist=False, lazy="raise")


class ZeekrAccount(Base):
    """Encrypted Zeekr cloud account credentials, APK secrets, and active session."""

    __tablename__ = "zeekr_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    username: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    country_code: Mapped[str] = mapped_column(String(8), default="ES", nullable=False)
    region_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    encrypted_password: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_apk_secrets: Mapped[str] = mapped_column(Text, nullable=False)
    encrypted_session_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    api_requests_today: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    api_requests_total: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    inserted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    cars: Mapped[list[Car]] = relationship(back_populates="account", lazy="raise")


class WebUser(Base):
    """Local administrator user for ZeekrMate Web UI authentication."""

    __tablename__ = "web_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    token_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    inserted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )


class Car(Base):
    """Vehicle metadata linked to CarSettings and ZeekrAccount."""

    __tablename__ = "cars"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    eid: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    vid: Mapped[int | None] = mapped_column(BigInteger, unique=True, nullable=True)
    vin: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trim_badging: Mapped[str | None] = mapped_column(String(64), nullable=True)
    marketing_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    exterior_color: Mapped[str | None] = mapped_column(String(64), nullable=True)
    efficiency: Mapped[float | None] = mapped_column(Float, default=0.153, nullable=True)
    display_priority: Mapped[int] = mapped_column(Integer, default=1, nullable=False)

    settings_id: Mapped[int] = mapped_column(
        ForeignKey("car_settings.id", ondelete="RESTRICT"), unique=True, nullable=False
    )
    account_id: Mapped[int | None] = mapped_column(
        ForeignKey("zeekr_accounts.id", ondelete="SET NULL"), nullable=True
    )

    inserted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    settings: Mapped[CarSettings] = relationship(back_populates="car", lazy="raise")
    account: Mapped[ZeekrAccount | None] = relationship(back_populates="cars", lazy="raise")

    __table_args__ = (Index("ix_cars_account_id", "account_id"),)


class Address(Base):
    """Cached reverse-geocoded addresses from OpenStreetMap Nominatim."""

    __tablename__ = "addresses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    osm_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    osm_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    house_number: Mapped[str | None] = mapped_column(String(32), nullable=True)
    road: Mapped[str | None] = mapped_column(String(255), nullable=True)
    neighbourhood: Mapped[str | None] = mapped_column(String(255), nullable=True)
    city: Mapped[str | None] = mapped_column(String(255), nullable=True)
    county: Mapped[str | None] = mapped_column(String(255), nullable=True)
    postcode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    state: Mapped[str | None] = mapped_column(String(255), nullable=True)
    state_district: Mapped[str | None] = mapped_column(String(255), nullable=True)
    country: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw: Mapped[dict[str, Any] | None] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=True
    )

    inserted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    __table_args__ = (
        Index("ix_addresses_osm_id_osm_type", "osm_id", "osm_type", unique=True),
        Index("ix_addresses_lat_lon", "latitude", "longitude"),
    )


class GeoFence(Base):
    """User-defined geographical zone with optional charging tariff."""

    __tablename__ = "geofences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    radius: Mapped[int] = mapped_column(Integer, default=50, nullable=False)
    billing_type: Mapped[str] = mapped_column(String(16), default="per_kwh", nullable=False)
    tariff_mode: Mapped[str] = mapped_column(String(16), default="flat", nullable=False)
    timezone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cost_per_unit: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)
    session_fee: Mapped[Decimal | None] = mapped_column(Numeric(8, 4), nullable=True)

    inserted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )

    tariff_rules: Mapped[list[GeoFenceTariffRule]] = relationship(
        back_populates="geofence",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="GeoFenceTariffRule.priority, GeoFenceTariffRule.start_minute",
    )
    holidays: Mapped[list[GeoFenceHoliday]] = relationship(
        back_populates="geofence",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="GeoFenceHoliday.holiday_date",
    )


class GeoFenceTariffRule(Base):
    """Time-of-use (TOU) tariff rule inside a GeoFence."""

    __tablename__ = "geofence_tariff_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    geofence_id: Mapped[int] = mapped_column(
        ForeignKey("geofences.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    days_of_week: Mapped[str] = mapped_column(
        String(32), default="0,1,2,3,4,5,6,holiday", nullable=False
    )
    months: Mapped[str] = mapped_column(
        String(32), default="1,2,3,4,5,6,7,8,9,10,11,12", nullable=False
    )
    start_minute: Mapped[int] = mapped_column(Integer, nullable=False)
    end_minute: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_per_unit: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    geofence: Mapped[GeoFence] = relationship(back_populates="tariff_rules")

    __table_args__ = (
        CheckConstraint("start_minute >= 0 AND start_minute < 1440", name="ck_tariff_start_minute"),
        CheckConstraint(
            "end_minute > start_minute AND end_minute <= 1440", name="ck_tariff_end_minute"
        ),
        Index("ix_geofence_tariff_rules_geofence_id", "geofence_id"),
    )


class GeoFenceHoliday(Base):
    """Holiday calendar date for a GeoFence (billed with holiday/weekend rules)."""

    __tablename__ = "geofence_holidays"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    geofence_id: Mapped[int] = mapped_column(
        ForeignKey("geofences.id", ondelete="CASCADE"), nullable=False
    )
    holiday_date: Mapped[date] = mapped_column(Date, nullable=False)
    name: Mapped[str] = mapped_column(String(80), default="", nullable=False)

    geofence: Mapped[GeoFence] = relationship(back_populates="holidays")

    __table_args__ = (
        Index("ix_geofence_holidays_geofence_date", "geofence_id", "holiday_date", unique=True),
    )


class Drive(Base):
    """Recorded trip / drive session."""

    __tablename__ = "drives"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"), nullable=False)
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outside_temp_avg: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    inside_temp_avg: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    speed_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    avg_speed_kmh: Mapped[float | None] = mapped_column(Float, nullable=True)
    power_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    power_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_ideal_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    end_ideal_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    start_rated_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    end_rated_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    start_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    end_km: Mapped[float | None] = mapped_column(Float, nullable=True)
    distance: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ascent: Mapped[int | None] = mapped_column(Integer, nullable=True)
    descent: Mapped[int | None] = mapped_column(Integer, nullable=True)

    start_position_id: Mapped[int | None] = mapped_column(
        PKBigInt,
        ForeignKey("positions.id", ondelete="SET NULL", use_alter=True, name="fk_drives_start_pos"),
        nullable=True,
    )
    end_position_id: Mapped[int | None] = mapped_column(
        PKBigInt,
        ForeignKey("positions.id", ondelete="SET NULL", use_alter=True, name="fk_drives_end_pos"),
        nullable=True,
    )
    start_address_id: Mapped[int | None] = mapped_column(
        ForeignKey("addresses.id", ondelete="SET NULL"), nullable=True
    )
    end_address_id: Mapped[int | None] = mapped_column(
        ForeignKey("addresses.id", ondelete="SET NULL"), nullable=True
    )
    start_geofence_id: Mapped[int | None] = mapped_column(
        ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True
    )
    end_geofence_id: Mapped[int | None] = mapped_column(
        ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True
    )

    zeekr_trip_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    zeekr_report_time: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    consumption_kwh_per_100km: Mapped[float | None] = mapped_column(Float, nullable=True)
    regeneration_wh: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(24), default="live", nullable=False)

    __table_args__ = (
        CheckConstraint(
            "end_date IS NULL OR end_date >= start_date", name="drives_positive_duration"
        ),
        Index("ix_drives_car_start_date", "car_id", "start_date"),
        Index(
            "uq_drives_car_open",
            "car_id",
            unique=True,
            postgresql_where=text("end_date IS NULL"),
            sqlite_where=text("end_date IS NULL"),
        ),
        Index(
            "uq_drives_car_zeekr_trip",
            "car_id",
            "zeekr_trip_id",
            unique=True,
            postgresql_where=text("zeekr_trip_id IS NOT NULL"),
            sqlite_where=text("zeekr_trip_id IS NOT NULL"),
        ),
        Index("ix_drives_start_position_id", "start_position_id"),
        Index("ix_drives_end_position_id", "end_position_id"),
        Index("ix_drives_start_address_id", "start_address_id"),
        Index("ix_drives_end_address_id", "end_address_id"),
        Index("ix_drives_start_geofence_id", "start_geofence_id"),
        Index("ix_drives_end_geofence_id", "end_geofence_id"),
    )


class Position(Base):
    """Time-series telemetry sample for a vehicle."""

    __tablename__ = "positions"

    id: Mapped[int] = mapped_column(PKBigInt, primary_key=True, autoincrement=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"), nullable=False)
    drive_id: Mapped[int | None] = mapped_column(
        ForeignKey("drives.id", ondelete="SET NULL"), nullable=True
    )
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    latitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(Numeric(9, 6), nullable=False)
    elevation: Mapped[int | None] = mapped_column(Integer, nullable=True)
    speed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    power: Mapped[int | None] = mapped_column(Integer, nullable=True)
    odometer: Mapped[float | None] = mapped_column(Float, nullable=True)
    ideal_battery_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    est_battery_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    rated_battery_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    projected_100_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    battery_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usable_battery_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outside_temp: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    inside_temp: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    is_climate_on: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    tpms_pressure_fl: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    tpms_pressure_fr: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    tpms_pressure_rl: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    tpms_pressure_rr: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    tpms_temp_fl: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    tpms_temp_fr: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    tpms_temp_rl: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    tpms_temp_rr: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    aux_battery_voltage: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    usage_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    engine_status: Mapped[str | None] = mapped_column(String(32), nullable=True)

    __table_args__ = (
        Index("ix_positions_car_date", "car_id", "date"),
        Index("ix_positions_drive_date", "drive_id", "date"),
    )


class ChargingProcess(Base):
    """Aggregated charging session."""

    __tablename__ = "charging_processes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"), nullable=False)
    position_id: Mapped[int | None] = mapped_column(
        PKBigInt, ForeignKey("positions.id", ondelete="SET NULL"), nullable=True
    )
    address_id: Mapped[int | None] = mapped_column(
        ForeignKey("addresses.id", ondelete="SET NULL"), nullable=True
    )
    geofence_id: Mapped[int | None] = mapped_column(
        ForeignKey("geofences.id", ondelete="SET NULL"), nullable=True
    )
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    charge_energy_added: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    charge_energy_used: Mapped[Decimal | None] = mapped_column(Numeric(8, 3), nullable=True)
    start_ideal_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    end_ideal_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    start_rated_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    end_rated_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    start_battery_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_battery_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_min: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outside_temp_avg: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    cost: Mapped[Decimal | None] = mapped_column(Numeric(8, 2), nullable=True)
    cost_manual: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (
        CheckConstraint(
            "end_date IS NULL OR end_date >= start_date",
            name="charging_processes_positive_duration",
        ),
        Index("ix_charging_processes_car_start", "car_id", "start_date"),
        Index(
            "uq_charging_processes_car_open",
            "car_id",
            unique=True,
            postgresql_where=text("end_date IS NULL"),
            sqlite_where=text("end_date IS NULL"),
        ),
        Index("ix_charging_processes_position_id", "position_id"),
        Index("ix_charging_processes_address_id", "address_id"),
        Index("ix_charging_processes_geofence_id", "geofence_id"),
    )


class Charge(Base):
    """Granular telemetry sample inside a ChargingProcess."""

    __tablename__ = "charges"

    id: Mapped[int] = mapped_column(PKBigInt, primary_key=True, autoincrement=True)
    charging_process_id: Mapped[int] = mapped_column(
        ForeignKey("charging_processes.id", ondelete="CASCADE"), nullable=False
    )
    date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    battery_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    usable_battery_level: Mapped[int | None] = mapped_column(Integer, nullable=True)
    charge_energy_added: Mapped[Decimal] = mapped_column(
        Numeric(8, 3), default=Decimal("0.000"), nullable=False
    )
    charger_actual_current: Mapped[float | None] = mapped_column(Float, nullable=True)
    charger_phases: Mapped[int | None] = mapped_column(Integer, nullable=True)
    charger_power: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    charger_voltage: Mapped[float | None] = mapped_column(Float, nullable=True)
    fast_charger_present: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    ideal_battery_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    rated_battery_range_km: Mapped[Decimal | None] = mapped_column(Numeric(7, 2), nullable=True)
    outside_temp: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    raw_charger_state: Mapped[str | None] = mapped_column(String(16), nullable=True)

    __table_args__ = (Index("ix_charges_process_date", "charging_process_id", "date"),)


class State(Base):
    """Continuous operational state timeline per vehicle."""

    __tablename__ = "states"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    start_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="positive_duration"),
        Index(
            "states_car_id__end_date_IS_NULL_index",
            "car_id",
            unique=True,
            postgresql_where=text("end_date IS NULL"),
            sqlite_where=text("end_date IS NULL"),
        ),
        Index("ix_states_car_start", "car_id", "start_date"),
    )
