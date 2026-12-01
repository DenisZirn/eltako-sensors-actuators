"""Stable ELTAKO identity for EEDTOY imports.

``device_type`` always wins over a user-edited display ``name``.
Only legacy YAML with no technical identity uses the historical name fallback.
"""
from __future__ import annotations

from typing import Any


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
    if model:
        return model
    technical = [
        str(value).strip().upper()
        for source in (device, raw)
        for key in ("model", "device_family", "profile_key", "eltako")
        if (value := source.get(key)) not in (None, "")
    ]
    if technical:
        return " ".join(technical)
    return " ".join(str(value or "").upper() for value in (device.get("name"), raw.get("name"))).strip()


def is_model(device: Any, *models: str) -> bool:
    text = device_identity_text(device)
    return any(str(model).upper() in text for model in models)
