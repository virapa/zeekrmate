"""Tests for Zeekr vehicle presets."""

from decimal import Decimal

from zeekrmate.zeekr.presets import detect_preset_from_vehicle_data, get_preset


def test_detect_zeekr_7x_long_range():
    preset = detect_preset_from_vehicle_data({"modelName": "Zeekr 7X Long Range"})
    assert preset.key == "zeekr_7x_lr"
    assert preset.usable_kwh_new == Decimal("94.00")
    assert preset.max_dc_charge_kw == 400
    assert preset.lfp_battery is False


def test_detect_zeekr_7x_standard_lfp():
    preset = detect_preset_from_vehicle_data({"modelName": "Zeekr 7X Core RWD"})
    assert preset.key == "zeekr_7x_std"
    assert preset.trim_badging == "Core RWD"
    assert preset.lfp_battery is True

    awd = detect_preset_from_vehicle_data({"modelName": "Zeekr 7X Privilege AWD"})
    assert awd.key == "zeekr_7x_awd"
    assert awd.trim_badging == "Privilege AWD"


def test_detect_zeekr_7gt_variants():
    lr = detect_preset_from_vehicle_data({"modelName": "Zeekr 7GT Long Range"})
    assert lr.key == "zeekr_7gt_lr"
    assert lr.model == "7GT"
    assert lr.usable_kwh_new == Decimal("97.00")
    assert lr.max_dc_charge_kw == 480
    assert lr.lfp_battery is False

    awd = detect_preset_from_vehicle_data({"modelName": "Zeekr 7GT Privilege AWD"})
    assert awd.key == "zeekr_7gt_awd"
    assert awd.usable_kwh_new == Decimal("97.00")
    assert awd.max_dc_charge_kw == 480

    std = detect_preset_from_vehicle_data({"modelName": "Zeekr 7GT Core RWD 75"})
    assert std.key == "zeekr_7gt_std"
    assert std.usable_kwh_new == Decimal("73.00")
    assert std.lfp_battery is True
    assert std.max_dc_charge_kw == 480


def test_detect_zeekr_x():
    preset = detect_preset_from_vehicle_data({"vehicleModel": "Zeekr X"})
    assert preset.key == "zeekr_x_lr"


def test_get_preset_fallback():
    assert get_preset("nonexistent").key == "zeekr_7x_lr"
