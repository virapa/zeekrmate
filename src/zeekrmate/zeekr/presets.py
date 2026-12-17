"""Vehicle model presets for Zeekr EVs, with Zeekr 7X Long Range as primary target."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class ZeekrModelPreset:
    """Default physical and charging characteristics for a Zeekr vehicle variant."""

    key: str
    label: str
    model: str
    trim_badging: str
    usable_kwh_new: Decimal
    gross_kwh: Decimal
    lfp_battery: bool
    efficiency: float
    max_dc_charge_kw: int
    max_ac_charge_kw: int
    architecture_v: int


ZEEKR_MODEL_PRESETS: dict[str, ZeekrModelPreset] = {
    "zeekr_7x_lr": ZeekrModelPreset(
        key="zeekr_7x_lr",
        label="Zeekr 7X Long Range RWD (100 kWh NMC / 800V)",
        model="7X",
        trim_badging="Long Range",
        usable_kwh_new=Decimal("94.00"),
        gross_kwh=Decimal("100.00"),
        lfp_battery=False,
        efficiency=0.153,
        max_dc_charge_kw=400,
        max_ac_charge_kw=22,
        architecture_v=800,
    ),
    "zeekr_7x_awd": ZeekrModelPreset(
        key="zeekr_7x_awd",
        label="Zeekr 7X Privilege AWD (100 kWh NMC / 800V)",
        model="7X",
        trim_badging="Privilege AWD",
        usable_kwh_new=Decimal("94.00"),
        gross_kwh=Decimal("100.00"),
        lfp_battery=False,
        efficiency=0.168,
        max_dc_charge_kw=400,
        max_ac_charge_kw=22,
        architecture_v=800,
    ),
    "zeekr_7x_std": ZeekrModelPreset(
        key="zeekr_7x_std",
        label="Zeekr 7X Core RWD (75 kWh LFP / 800V)",
        model="7X",
        trim_badging="Core RWD",
        usable_kwh_new=Decimal("71.00"),
        gross_kwh=Decimal("75.00"),
        lfp_battery=True,
        efficiency=0.156,
        max_dc_charge_kw=360,
        max_ac_charge_kw=22,
        architecture_v=800,
    ),
    "zeekr_7gt_lr": ZeekrModelPreset(
        key="zeekr_7gt_lr",
        label="Zeekr 7GT Long Range RWD (100 kWh NMC / 800V)",
        model="7GT",
        trim_badging="Long Range",
        usable_kwh_new=Decimal("97.00"),
        gross_kwh=Decimal("100.00"),
        lfp_battery=False,
        efficiency=0.148,
        max_dc_charge_kw=480,
        max_ac_charge_kw=22,
        architecture_v=800,
    ),
    "zeekr_7gt_awd": ZeekrModelPreset(
        key="zeekr_7gt_awd",
        label="Zeekr 7GT Privilege AWD (100 kWh NMC / 800V)",
        model="7GT",
        trim_badging="Privilege AWD",
        usable_kwh_new=Decimal("97.00"),
        gross_kwh=Decimal("100.00"),
        lfp_battery=False,
        efficiency=0.174,
        max_dc_charge_kw=480,
        max_ac_charge_kw=22,
        architecture_v=800,
    ),
    "zeekr_7gt_std": ZeekrModelPreset(
        key="zeekr_7gt_std",
        label="Zeekr 7GT Core RWD (75 kWh LFP / 800V)",
        model="7GT",
        trim_badging="Core RWD",
        usable_kwh_new=Decimal("73.00"),
        gross_kwh=Decimal("75.00"),
        lfp_battery=True,
        efficiency=0.141,
        max_dc_charge_kw=480,
        max_ac_charge_kw=22,
        architecture_v=800,
    ),
    "zeekr_001_lr": ZeekrModelPreset(
        key="zeekr_001_lr",
        label="Zeekr 001 Long Range (100 kWh NMC / 400V)",
        model="001",
        trim_badging="Long Range",
        usable_kwh_new=Decimal("94.00"),
        gross_kwh=Decimal("100.00"),
        lfp_battery=False,
        efficiency=0.161,
        max_dc_charge_kw=200,
        max_ac_charge_kw=22,
        architecture_v=400,
    ),
    "zeekr_001_awd": ZeekrModelPreset(
        key="zeekr_001_awd",
        label="Zeekr 001 Performance/Privilege AWD (100 kWh NMC / 400V)",
        model="001",
        trim_badging="Privilege AWD",
        usable_kwh_new=Decimal("94.00"),
        gross_kwh=Decimal("100.00"),
        lfp_battery=False,
        efficiency=0.175,
        max_dc_charge_kw=200,
        max_ac_charge_kw=22,
        architecture_v=400,
    ),
    "zeekr_x_lr": ZeekrModelPreset(
        key="zeekr_x_lr",
        label="Zeekr X Long Range (66 kWh NMC / 400V)",
        model="X",
        trim_badging="Long Range",
        usable_kwh_new=Decimal("64.00"),
        gross_kwh=Decimal("69.00"),
        lfp_battery=False,
        efficiency=0.148,
        max_dc_charge_kw=150,
        max_ac_charge_kw=22,
        architecture_v=400,
    ),
    "zeekr_generic": ZeekrModelPreset(
        key="zeekr_generic",
        label="Zeekr Generic EV",
        model="Zeekr",
        trim_badging="Standard",
        usable_kwh_new=Decimal("80.00"),
        gross_kwh=Decimal("85.00"),
        lfp_battery=False,
        efficiency=0.165,
        max_dc_charge_kw=250,
        max_ac_charge_kw=22,
        architecture_v=400,
    ),
}


def get_preset(key: str) -> ZeekrModelPreset:
    """Return a preset by key, falling back to zeekr_7x_lr if unknown."""
    return ZEEKR_MODEL_PRESETS.get(key, ZEEKR_MODEL_PRESETS["zeekr_7x_lr"])


def detect_preset_from_vehicle_data(data: dict[str, Any]) -> ZeekrModelPreset:
    """Heuristically choose the best preset from Zeekr vehicle-list metadata."""
    text = " ".join(
        str(data.get(field) or "")
        for field in (
            "vehicleModel",
            "modelName",
            "seriesName",
            "modelCode",
            "vehicleType",
            "trimName",
            "carType",
            "vehicleName",
        )
    ).lower()

    if "7gt" in text or "007gt" in text or "007 gt" in text:
        if "awd" in text or "privilege" in text or "performance" in text:
            return ZEEKR_MODEL_PRESETS["zeekr_7gt_awd"]
        if "standard" in text or "core" in text or "lfp" in text or "75" in text:
            return ZEEKR_MODEL_PRESETS["zeekr_7gt_std"]
        return ZEEKR_MODEL_PRESETS["zeekr_7gt_lr"]

    if "7x" in text or "cx1e" in text:
        if "awd" in text or "performance" in text or "privilege" in text:
            return ZEEKR_MODEL_PRESETS["zeekr_7x_awd"]
        if "standard" in text or "lfp" in text or "core" in text or "75" in text:
            return ZEEKR_MODEL_PRESETS["zeekr_7x_std"]
        return ZEEKR_MODEL_PRESETS["zeekr_7x_lr"]

    if "001" in text or "dc1e" in text:
        if "awd" in text or "performance" in text or "privilege" in text:
            return ZEEKR_MODEL_PRESETS["zeekr_001_awd"]
        return ZEEKR_MODEL_PRESETS["zeekr_001_lr"]

    if "zeekr x" in text or "bx1e" in text or text.strip() == "x":
        return ZEEKR_MODEL_PRESETS["zeekr_x_lr"]

    return ZEEKR_MODEL_PRESETS["zeekr_7x_lr"]
