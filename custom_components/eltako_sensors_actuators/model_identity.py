"""Stable ELTAKO identity for EEDTOY imports.

``device_type`` always wins over a user-edited display ``name``.
Only legacy YAML with no technical identity uses the historical name fallback.
"""
from __future__ import annotations

from typing import Any
import re


def technical_device_type(device: Any) -> str:
    if not isinstance(device, dict):
        return ""
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    return str(device.get("device_type") or raw.get("device_type") or "").strip().upper()


def device_identity_text(device: Any) -> str:
    """Authoritative model text; NEVER combine name with a known device_type.

    Other technical fields are fallback only when device_type is absent.
    An old import with no technical identity may still identify by name.
    """
    if not isinstance(device, dict):
        return ""
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    model = technical_device_type(device)
    if model and not re.fullmatch(r'[0-9A-F]{2}[-_][0-9A-F]{2}[-_][0-9A-F]{2}', model):
        return model
    technical = [
        str(value).strip().upper()
        for source in (device, raw)
        for key in ("model", "device_family", "profile_key", "eltako")
        if (value := source.get(key)) not in (None, "")
    ]
    technical = [value for value in technical
                 if not re.fullmatch(r"[0-9A-F]{2}[-_][0-9A-F]{2}[-_][0-9A-F]{2}", value)]
    if technical:
        return " ".join(technical)
    return " ".join(str(value or "").upper() for value in (device.get("name"), raw.get("name"))).strip()


def is_model(device: Any, *models: str) -> bool:
    text = device_identity_text(device)
    return any(str(model).upper() in text for model in models)


def _legacy_text(device: dict) -> str:
    """Historical model evidence; only used for known ambiguous exports."""
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    return " ".join(
        str(source.get(key) or "").upper()
        for source in (device, raw)
        for key in ("name", "model", "device_family", "profile_key", "comment")
    )


def _flag(device: dict, key: str) -> bool | None:
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    value = device.get(key)
    if value is None:
        value = raw.get(key)
    if value is None:
        return None
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "ja"}
    return bool(value)


def is_window_contact_profile(device: Any) -> bool:
    """FTKE/FFTE/FFG7B shared historical EEDTOY sensor profile."""
    if not isinstance(device, dict):
        return False
    eep = str(device.get("eep") or "").strip().upper()[:8]
    if eep not in {"F6-10-00", "A5-14-09"}:
        return False
    flag = _flag(device, "ffg7b_three_state")
    model = technical_device_type(device)
    if flag is not None:
        # EEDTOY's F6 profile deliberately exports FTKE for all three models.
        return flag and (not model or model in {"FTKE", "FFTE", "FFG7B"} or model.startswith(("F6-10-00", "A5-14-09")))
    return is_model(device, "FFG7B")


def is_fbht_temperature_profile(device: Any) -> bool:
    """Keep the old name discriminator for the explicitly shared FBH profile."""
    if not isinstance(device, dict):
        return False
    model = technical_device_type(device)
    if "FBHT" in model:
        return True
    if model and model not in {"FBH55ESB", "FBH55", "A5-08-01", "A5-08-01-FBH-FBHT"}:
        return False
    # In v0.1.169 the name/family selected the temperature-capable variant;
    # the shared EEDTOY flag alone did not distinguish FBH from FBHT.
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    evidence = " ".join(str(source.get(key) or "").upper()
                        for source in (device, raw) for key in ("name", "device_family"))
    if "FBHT" in evidence:
        return True
    if "FBH55" in evidence:
        return False
    return bool(_flag(device, "fbht_temperature"))


def has_ftkb_battery_profile(device: Any) -> bool:
    """FTK is a shared legacy export type, not proof of no battery sensor."""
    if not isinstance(device, dict):
        return False
    model = technical_device_type(device)
    if "FTKE" in model:
        return False
    if "FTKB" in model:
        return True
    if model and model not in {"FTK", "D5-00-01"}:
        return False
    evidence = _legacy_text(device)
    return "FTKB" in evidence and "FTKE" not in evidence
