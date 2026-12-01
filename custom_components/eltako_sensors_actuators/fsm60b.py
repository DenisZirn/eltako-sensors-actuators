"""FSM60B-specific identity and mode-4 battery handling (EEP A5-30-01)."""
from __future__ import annotations

from .model_identity import device_identity_text, technical_device_type

from typing import Any
import re


def is_fsm60b_rocker(device: dict[str, Any]) -> bool:
    """The FSM60B rocker modes share RPS / F6-02-01.

    Never infer another hardware model from an editable display name when
    EEDTOY has supplied an authoritative device_type.
    """
    if not isinstance(device, dict):
        return False
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    eep = str(device.get("eep") or raw.get("eep") or "").strip().upper()
    return eep == "F6-02-01" and "FSM60B" in device_identity_text(device)


def _configured_fsm60b_mode(device: dict[str, Any]) -> int | None:
    """Return the explicit EEDTOY operating_mode (1..4), if present.

    This is metadata about the physical jumper, not a decoded RPS button
    command and not a heating operating mode.  The display name is never used.
    Raw YAML is supported for older stored config entries as well.
    """
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    for key in ("operating_mode", "fsm60b_mode"):
        value = device.get(key)
        if value in (None, ""):
            value = raw.get(key)
        if value in (None, ""):
            continue
        candidate = str(value).strip().upper()
        match = re.fullmatch(r"(?:BA|MODE|MODUS|BETRIEBSART)[\s_:-]*([1-4])", candidate)
        if candidate in {"1", "2", "3", "4"}:
            return int(candidate)
        return int(match.group(1)) if match else None
    return None


def fsm60b_rocker_mode(device: dict[str, Any]) -> int | None:
    """Resolve BA1/BA2 exclusively from configuration and technical profiles.

    BA1 and BA2 share F6-02-01, so the EEP cannot select the mode.  An
    explicit operating_mode always wins over a legacy profile identifier.
    """
    if not is_fsm60b_rocker(device):
        return None

    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    if any(source.get(key) not in (None, "")
           for source in (device, raw)
           for key in ("operating_mode", "fsm60b_mode")):
        mode = _configured_fsm60b_mode(device)
        return mode if mode in (1, 2) else None

    for source in (device, raw):
        for key in ("profile_key", "device_type", "model", "device_family", "eltako"):
            value = str(source.get(key) or "").strip().upper()
            if "FSM60B" not in value:
                continue
            match = re.search(r"(?:BA|BETRIEBSART|MODUS|MODE)[\s_:-]*([12])\b", value)
            if match:
                return int(match.group(1))
    return None


def is_fsm60b_mode2(device: dict[str, Any]) -> bool:
    """True for FSM60B BA2, respecting configured technical profile data."""
    return fsm60b_rocker_mode(device) == 2


def fsm60b_mode2_rps_state(button_action: Any) -> bool | None:
    """Return BA2's switch command; None means no change.

    ELTAKO documents BA2 as the right-hand double rocker:
      0x70 = upper right -> ON
      0x50 = lower right -> OFF
      0x00 = release -> ignore for the latched switch state
    A generic `pressed = (button_action != 0)` would map *both* commands
    to True and cause the user's permanently-on indication.
    """
    if isinstance(button_action, bool):
        return None
    try:
        code = int(button_action, 0) if isinstance(button_action, str) else int(button_action)
    except (TypeError, ValueError):
        return None
    return {0x70: True, 0x50: False}.get(code)


def is_fsm60b_mode4(device: dict[str, Any]) -> bool:
    """Only FSM60B configured for EEP A5-30-01 (mode 4).

    Accept legacy EEDTOY rows without operating_mode, provided an actual
    FSM60B model identifier is present.  Custom display names alone must not
    override an explicit, different technical device type.
    """
    if not isinstance(device, dict):
        return False
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    if str(device.get("eep") or raw.get("eep") or "").upper() != "A5-30-01":
        return False
    explicit = device_identity_text(device)
    legacy_name = str(device.get("name") or raw.get("name") or "").upper()
    technical = explicit.strip()
    # Technical model identification wins over the cosmetic device name.
    # EEDTOY legacy rows sometimes carry only the generic EEP in device_type;
    # for those rows retain the original FSM60B-name compatibility fallback.
    if "FSM60B" in technical:
        pass
    elif not technical_device_type(device) and (not technical or technical in {"A5-30-01", "A5_30_01"}):
        if "FSM60B" not in legacy_name:
            return False
    else:
        return False
    if any(source.get(key) not in (None, "")
           for source in (device, raw)
           for key in ("operating_mode", "fsm60b_mode")):
        return _configured_fsm60b_mode(device) == 4
    return True  # Legacy BA4: A5-30-01 uniquely identifies this FSM60B mode.


def battery_low(db2: int) -> bool:
    """EEP A5-30-01 SVC: full DB2 0..120=LOW, 121..255=OK."""
    if not isinstance(db2, int) or not 0 <= db2 <= 255:
        raise ValueError("DB2 must be one byte")
    return db2 <= 120


def is_fsm60b_mode3(device: dict[str, Any]) -> bool:
    """Recognize mode 3 from its configured EEP and technical model.

    Cosmetic names remain a compatibility fallback for old EEDTOY exports,
    never a replacement for an explicitly different hardware model.
    """
    if not isinstance(device, dict):
        return False
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    if str(device.get("eep") or raw.get("eep") or "").upper() != "A5-30-03":
        return False
    technical = device_identity_text(device)
    name = str(device.get("name") or raw.get("name") or "").upper()
    if "FSM60B" in technical:
        pass
    elif not technical_device_type(device) and (not technical or technical in {"A5-30-03", "A5_30_03"}):
        if "FSM60B" not in name:
            return False
    else:
        return False
    if any(source.get(key) not in (None, "")
           for source in (device, raw)
           for key in ("operating_mode", "fsm60b_mode")):
        return _configured_fsm60b_mode(device) == 3
    return True  # Legacy BA3: A5-30-03 plus FSM60B identifies this mode.


def normalize_fsm60b_mode3(decoded: dict[str, Any]) -> None:
    """Interpret only actual FSM60B BA3 A5-30-03 water telegrams.

    ELTAKO's published FSM60B table defines A5-30-03 DB1=0x0F/0x1F.
    EnOcean A5-30-03 specifies DB0=0x08 (data) and DB1 bit 4 as wake:
    0x0F -> alarm/water, 0x1F -> normal/dry.

    A previous implementation incorrectly accepted DB1=0x00/0xFF and
    DB0=0x0E. Those values belong to the FSM60B BA4 A5-30-01 contact
    profile, and caused physical mode 4 traffic to appear as wet/dry when
    the YAML selected mode 3.
    """
    remove_keys = (
        "moisture", "wet", "water_alarm", "state", "smoke_alarm",
        "temperature", "temperature_raw", "alarm", "pressed", "open", "closed",
    )
    data_hex = str(decoded.get("data_hex") or decoded.get("value") or "")
    try:
        payload = bytes.fromhex(data_hex.replace(":", " ").replace("-", " "))
    except (ValueError, TypeError):
        payload = b""
    for key in remove_keys:
        decoded.pop(key, None)

    if decoded.get("learn") or decoded.get("learn_telegram"):
        decoded["ignored"] = True
        decoded["telegram_type"] = "fsm60b_mode_3_teach_in"
        return

    if len(payload) == 4 and payload[3] == 0x0E and payload[2] in (0x00, 0xFF):
        # Distinguishable A5-30-01 contact data received under a BA3 config.
        # Expose an actionable diagnostic but never publish a water state.
        decoded["ignored"] = True
        decoded["profile_mismatch"] = True
        decoded["configured_operating_mode"] = 3
        decoded["received_operating_mode"] = 4
        decoded["telegram_type"] = "fsm60b_mode_3_profile_mismatch"
        return

    if len(payload) != 4 or payload[3] != 0x08 or payload[2] not in (0x0F, 0x1F):
        decoded["ignored"] = True
        decoded["telegram_type"] = "fsm60b_mode_3_ignored"
        return

    wet = payload[2] == 0x0F
    decoded.pop("ignored", None)
    decoded.pop("profile_mismatch", None)
    decoded.update({
        "moisture": wet,
        "wet": wet,
        "water_alarm": wet,
        "state": "nass" if wet else "trocken",
        "telegram_type": "fsm60b_mode_3_moisture",
        "water_alarm_raw": payload[2],
    })
