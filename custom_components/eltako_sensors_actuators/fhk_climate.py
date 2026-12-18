"""Configure the physical Series-14 operating direction; never switch it by RF."""
from __future__ import annotations

from typing import Any

from .model_identity import device_identity_text
from .room_temperature import normalize_enocean_id

CONF_FHK_CLIMATE_MODES = "fhk_climate_modes"
FHK_CLIMATE_MODES = ("heat", "cool", "heat_cool")
DEFAULT_FHK_CLIMATE_MODE = "heat_cool"


def is_fhk14_climate(device: Any) -> bool:
    if not isinstance(device, dict):
        return False
    if str(device.get("platform") or "").lower() != "climate":
        return False
    if str(device.get("eep") or "").upper() != "A5-10-06":
        return False
    model = device_identity_text(device)
    return (
        ("FHK14" in model or "F4HK14" in model or " FHK " in f" {model} ")
        and "FAE14LPR" not in model
    )


def resolve_fhk_climate_mode(device: dict, options: dict | None = None) -> str:
    """Default every unconfigured FHK14/F4HK14 channel to HK."""
    if not is_fhk14_climate(device):
        return "heat"
    modes = (options or {}).get(CONF_FHK_CLIMATE_MODES)
    key = normalize_enocean_id(device.get("id"))
    mode = modes.get(key) if isinstance(modes, dict) and key else None
    return mode if mode in FHK_CLIMATE_MODES else DEFAULT_FHK_CLIMATE_MODE


def set_fhk_climate_mode(device: dict, options: dict, mode: str) -> dict:
    key = normalize_enocean_id(device.get("id"))
    if not key or not is_fhk14_climate(device) or mode not in FHK_CLIMATE_MODES:
        raise ValueError("Invalid FHK climate mode or device")
    result = dict(options)
    previous = result.get(CONF_FHK_CLIMATE_MODES)
    modes = dict(previous) if isinstance(previous, dict) else {}
    modes[key] = mode
    result[CONF_FHK_CLIMATE_MODES] = modes
    return result
