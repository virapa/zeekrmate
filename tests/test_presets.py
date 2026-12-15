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
    preset = detect_preset_from_vehicle_data({"modelName": "Zeekr 7X Standard Core"})
    assert preset.key == "zeekr_7x_std"
    assert preset.lfp_battery is True


def test_detect_zeekr_x():
    preset = detect_preset_from_vehicle_data({"vehicleModel": "Zeekr X"})
    assert preset.key == "zeekr_x_lr"


def test_get_preset_fallback():
    assert get_preset("nonexistent").key == "zeekr_7x_lr"
