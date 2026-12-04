"""Conservative FUTH55D/55ED/65D room and hygrostat channel routing.

A5-10-06 FHK room 1 transmits at base+1; A5-10-12 hygrostat transmits
at base+0x12. A legacy EEDTOY import could assign the hygrostat address
as the thermostat ID. Fix only the explicitly known room-1 misassignment.
No other EnOcean device or custom multi-room FUTH channel is rewritten.
"""
from __future__ import annotations

import math

from .model_identity import device_identity_text, technical_device_type, is_model


def is_futh(device: dict) -> bool:
    if not isinstance(device, dict):
        return False
    return is_model(device, "FUTH55", "FUTH65D")


def _replace_last_byte(address: str, expected: int, replacement: int) -> str | None:
    """Change only the last byte of a well-formed EnOcean ID, no carryover."""
    parts = str(address or "").upper().split("-")
    if len(parts) != 4 or any(len(part) != 2 for part in parts):
        return None
    try:
        octets = [int(part, 16) for part in parts]
    except ValueError:
        return None
    if octets[-1] != expected:
        return None
    octets[-1] = replacement
    return "-".join(f"{byte:02X}" for byte in octets)


def normalize_futh_devices(devices: list[dict]) -> list[dict]:
    """Normalize room-1 FUTH IDs and expose its A5-10-12 channel automatically.

    This is a runtime-only expansion. No saved YAML or existing HA climate
    unique ID is modified. An explicitly imported A5-10-12 sender wins over
    the generated definition, so humidity is never duplicated.
    """
    result: list[dict] = []
    for device in devices or []:
        if not isinstance(device, dict) or not is_futh(device):
            result.append(device)
            continue
        d = dict(device)
        addr = str(d.get("id") or "").upper()
        eep = str(d.get("eep") or "").upper()
        if eep == "A5-10-06":
            corrected = _replace_last_byte(addr, 0x12, 0x01)
            if corrected:
                d["_registry_original_id"] = addr
                d["id"] = corrected
        elif eep == "A5-10-12":
            corrected = _replace_last_byte(addr, 0x01, 0x12)
            if corrected:
                d["_registry_original_id"] = addr
                d["id"] = corrected
        result.append(d)

    # Keep a canonical room-1 climate record for deriving the companion
    # channel, but do not manufacture IDs for unknown multi-room layouts.
    room_1 = {}
    for d in result:
        if not isinstance(d, dict) or not is_futh(d):
            continue
        if (str(d.get("eep") or "").upper() != "A5-10-06"
                or str(d.get("platform") or "").lower() != "climate"):
            continue
        room_addr = str(d.get("id") or "").upper()
        hygro_addr = _replace_last_byte(room_addr, 0x01, 0x12)
        if hygro_addr:
            room_1[hygro_addr] = d

    present = {
        (str(d.get("id") or "").upper(), str(d.get("eep") or "").upper())
        for d in result if isinstance(d, dict)
    }
    for hygro_addr, parent in room_1.items():
        parent_addr = str(parent.get("_registry_original_id") or parent["id"]).upper()
        # If imported explicitly, attach it to the same HA device without
        # altering its existing entity identity or decoding profile.
        for d in result:
            if (isinstance(d, dict) and is_futh(d)
                    and str(d.get("id") or "").upper() == hygro_addr
                    and str(d.get("eep") or "").upper() == "A5-10-12"
                    and str(d.get("platform") or "").lower() == "sensor"):
                d["futh_parent_id"] = parent_addr
                d["futh_temperature_sender_id"] = hygro_addr
                parent["futh_temperature_sender_id"] = hygro_addr
        if (hygro_addr, "A5-10-12") in present:
            continue
        parent["futh_temperature_sender_id"] = hygro_addr
        companion = dict(parent)
        companion.update({
            "id": hygro_addr,
            "eep": "A5-10-12",
            "platform": "sensor",
            "room_controller_mode": "hygrostat",
            "futh55ed_mode": "hygrostat",
            "futh_auto_hygrostat": True,
            "futh_parent_id": parent_addr,
            "futh_temperature_sender_id": hygro_addr,
        })
        # A new physical sender must not inherit the climate unique_id or
        # its virtual outbound sender attributes.
        for key in ("unique_id", "sender_id", "sender_eep", "_registry_original_id"):
            companion.pop(key, None)
        raw = dict(companion.get("raw") or {}) if isinstance(companion.get("raw"), dict) else {}
        for key in ("unique_id", "sender_id", "sender_eep"):
            raw.pop(key, None)
        raw["room_controller_mode"] = "hygrostat"
        raw["futh55ed_mode"] = "hygrostat"
        companion["raw"] = raw
        result.append(companion)
        present.add((hygro_addr, "A5-10-12"))
    return result


class FuthTemperatureChannel:
    """One A5-10-12 measurement and EMA per physical FUTH, scoped to a gateway.

    Both sensor and climate can receive the same telegram. Process that
    object only once, including if the HA temperature entity is disabled.
    """
    def __init__(self, sender_id: str) -> None:
        self.sender_id = sender_id.upper()
        self.value = None
        self.raw_temperature = None
        self._ema = None
        self._last_telegram = None
        self._listeners = []

    def subscribe(self, callback):
        self._listeners.append(callback)
        def remove():
            if callback in self._listeners:
                self._listeners.remove(callback)
        return remove

    def _publish(self, value):
        self.value = value
        for callback in tuple(self._listeners):
            callback(value)

    @staticmethod
    def _number(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(number) or not 0 <= number <= 40:
            return None
        return number

    def restore(self, value):
        """Only restore the actual A5-10-12 sensor, never old climate data."""
        if self.value is None:
            number = self._number(value)
            if number is not None:
                self._publish(number)

    def update(self, telegram):
        """Accept only valid measurement telegrams from the linked hygrostat."""
        if (str(telegram.sender_id).upper() != self.sender_id
                or str(telegram.eep or "").upper()[:8] != "A5-10-12"):
            return False
        # The gateway dispatches the same object to all listeners.
        if self._last_telegram is telegram:
            return True
        decoded = telegram.decoded or {}
        if (decoded.get("tx_echo") or decoded.get("learn")
                or decoded.get("learn_telegram") or decoded.get("ignored")
                or decoded.get("direction") in {"to_actuator", "tx", "controller"}):
            return True
        number = self._number(decoded.get("temperature"))
        if number is None:
            return True
        self._last_telegram = telegram
        self.raw_temperature = number
        self._ema = number if self._ema is None else 0.25 * number + 0.75 * self._ema
        self._publish(round(self._ema, 2))
        return True


def futh_temperature_channel(gateway, device):
    sender = device.get("futh_temperature_sender_id")
    if not sender or not is_futh(device):
        return None
    if not hasattr(gateway, "_futh_temperature_channels"):
        gateway._futh_temperature_channels = {}
    sender = str(sender).upper()
    return gateway._futh_temperature_channels.setdefault(sender, FuthTemperatureChannel(sender))
