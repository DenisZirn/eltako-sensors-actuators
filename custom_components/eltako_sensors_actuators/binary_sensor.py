from __future__ import annotations

from .localization import display_label

from .model_identity import device_identity_text

import asyncio
import logging
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.helpers import entity_registry as er

from .futh_profiles import is_futh, normalize_futh_devices
from .fsm60b import is_fsm60b_mode2, is_fsm60b_rocker, fsm60b_rocker_mode, fsm60b_mode2_rps_state, is_fsm60b_mode3, is_fsm60b_mode4
from .const import CONF_DEVICES, DOMAIN
from .diagnostics import diagnostic_event
from .device_profiles import is_fws81_device, is_legacy_frw_device
from .ftr_profiles import is_ftr_temperature_device
from .bus.eep_ffg7b import enrich_ffg7b_decoded
from .entity_base import EltakoBaseEntity, EltakoGatewayEntity, EltakoYamlEntity, _f4usm61b_mode, _futh55ed_mode, _is_f4usm61b_device, _is_futh55ed_device, _is_ffg7b_device, _is_frwb_device, _is_fts14em_device, _fts14em_inverted, device_key, legacy_device_key, normalize_eep, normalize_platform

_LOGGER = logging.getLogger(__name__)

_BINARY_SENSOR_TRANSLATION_KEYS = {
    "summer_mode": "summer_mode",
    "movement": "movement",
    "rain": "rain",
    "battery_low": "battery_low",
    "window_open": "window_open",
    "contact_open": "contact_open",
    "actuator_obstructed": "actuator_obstructed",
    "temperature_sensor_failure": "temperature_sensor_failure",
}

_BINARY_SENSOR_SUFFIX_TRANSLATION_KEYS = {
    "Fenster offen": "window_open",
    "Kontakt offen": "contact_open",
    "Wasseralarm": "water_alarm",
    "Rauchalarm": "smoke_alarm",
    "Bewegung": "movement",
    "Belegung": "occupancy",
    "Schaltzustand": "switch_state",
    "Heizanforderung": "heating_demand",
    "Frostschutz": "frost_protection",
    "Batterie niedrig": "battery_low",
    "Ventil blockiert": "actuator_obstructed",
    "Temperaturfehler": "temperature_sensor_failure",
}


def _device_identity_values(device: dict[str, Any]) -> tuple[str, ...]:
    """Return technical EEDTOY identity values, excluding the display name."""
    if not isinstance(device, dict):
        return ()
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    values = (
        device.get("profile_key"),
        device.get("device_type"),
        device.get("model"),
        device.get("device_family"),
        device.get("eltako"),
        raw.get("profile_key"),
        raw.get("device_type"),
        raw.get("model"),
        raw.get("device_family"),
        raw.get("eltako"),
    )
    return tuple(str(value or "").strip().upper() for value in values if str(value or "").strip())


def _explicit_device_type(device: dict[str, Any]) -> str:
    """Stable model identity exported by EEDTOY; never derive from name."""
    if not isinstance(device, dict):
        return ""
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    return str(device.get("device_type") or raw.get("device_type") or "").strip().upper()


def _legacy_device_name_text(device: dict[str, Any]) -> str:
    """Return legacy name text used only for old EEDTOY YAML compatibility."""
    if not isinstance(device, dict):
        return ""
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    return " ".join(str(value or "") for value in (device.get("name"), raw.get("name"))).upper()


def _is_wall_rocker_device(device: dict[str, Any]) -> bool:
    """Return True for F2T55, FT55 and F4T55E wall rockers."""
    identity = _explicit_device_type(device)
    models = ("F2T55", "F4T55E", "FT55", "F6-02-01-2CH", "F6-02-01-4CH")
    if identity:
        return any(model in identity for model in models)
    technical = device_identity_text(device)
    if any(model in technical for model in models):
        return True
    # Legacy only when EEDTOY supplies no explicit device_type.
    legacy = _legacy_device_name_text(device) if not technical else ""
    return any(model in legacy for model in ("F2T55", "F4T55E", "FT55"))


def _rocker_position_count(device: dict[str, Any]) -> int | None:
    """Return the explicit EEDTOY rocker position count when available."""
    if not isinstance(device, dict):
        return None
    identity = _explicit_device_type(device)
    if identity:
        if "F2T55" in identity or "F6-02-01-2CH" in identity:
            return 2
        if any(model in identity for model in ("F4T55E", "FT55", "F6-02-01-4CH")):
            return 4
        return None

    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    value = device.get("rocker_positions", raw.get("rocker_positions"))
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = None
    if count in {2, 4}:
        return count

    technical = device_identity_text(device)
    if "F6-02-01-2CH" in technical or "F2T55" in technical:
        return 2
    if "F6-02-01-4CH" in technical or "F4T55E" in technical or "FT55" in technical:
        return 4

    legacy = _legacy_device_name_text(device)
    if "F2T55" in legacy:
        return 2
    if "F4T55E" in legacy or "FT55" in legacy:
        return 4
    return None


def _is_two_channel_wall_rocker(device: dict[str, Any]) -> bool:
    """Return True for F2T55-family single-rocker, two-signal buttons."""
    return _rocker_position_count(device) == 2


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    data = {**entry.data, **entry.options}
    gateway = hass.data[DOMAIN][entry.entry_id]
    devices = normalize_futh_devices(data.get(CONF_DEVICES) or [])

    entities: list[BinarySensorEntity] = _gateway_binary_entities(gateway)

    for device in devices:
        if not isinstance(device, dict):
            continue
        platform = normalize_platform(device.get("platform"))
        eep = normalize_eep(device.get("eep"))

        # FHK61U confirms the physical switching relay with ORG=0x05.
        # This is not equivalent to the generic FHK61 operation-mode RPS.
        if (
            platform == "climate" and eep == "A5-10-06"
            and "FHK61U" in str(device.get("device_type") or "").upper()
        ):
            entities.append(EltakoFhk61URelayFeedback(gateway, device))

        if is_legacy_frw_device(device):
            entities.append(
                EltakoYamlBinarySensor(
                    gateway, device, "smoke_alarm", BinarySensorDeviceClass.SMOKE,
                    suffix="Rauchalarm",
                )
            )
            entities.append(
                EltakoYamlBinarySensor(
                    gateway, device, "battery_low", BinarySensorDeviceClass.BATTERY,
                    suffix="Batterie niedrig",
                )
            )
            continue

        if is_fws81_device(device):
            entities.append(
                EltakoYamlBinarySensor(
                    gateway, device, "water", BinarySensorDeviceClass.MOISTURE,
                    suffix="Wasseralarm",
                )
            )
            continue

        if _is_fts14em_device(device) and eep == "F6-02-01":
            entities.append(EltakoFTS14EMInputBinarySensor(gateway, device))
            continue

        if _is_wall_rocker_device(device) and eep == "F6-02-01":
            entities.extend(_rocker_position_entities(gateway, device))
            continue

        if _is_f4usm61b_device(device):
            mode = _f4usm61b_mode(device)
            if mode == 1 and eep == "F6-02-01":
                # One sender (Base-ID+1), four inputs:
                # E1=0x70, E2=0x50, E3=0x30, E4=0x10, release=0x00.
                entities.extend(
                    _f4usm61b_input_entities(
                        gateway,
                        device,
                        ((1, 0x70), (2, 0x50), (3, 0x30), (4, 0x10)),
                    )
                )
            elif mode == 5 and eep == "F6-02-01":
                # Two senders. Channel 1 represents E1/E2, channel 2 E3/E4.
                channel = _f4usm61b_channel_number(device)
                if channel == 1:
                    inputs = ((1, 0x70), (2, 0x50))
                elif channel == 2:
                    inputs = ((3, 0x70), (4, 0x50))
                else:
                    inputs = ()
                    _LOGGER.warning(
                        "F4USM61B mode 5 channel cannot be determined for id=%s name=%s",
                        device.get("id"),
                        device.get("name"),
                    )
                entities.extend(_f4usm61b_input_entities(gateway, device, inputs))
            elif mode == 2 and eep == "A5-38-08":
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "state",
                        BinarySensorDeviceClass.POWER,
                        suffix="Schaltzustand",
                    )
                )
            elif mode in {3, 6} and eep == "A5-08-01":
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "movement",
                        BinarySensorDeviceClass.MOTION,
                        suffix="Bewegung",
                    )
                )
            elif mode in {4, 7} and eep == "D5-00-01":
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "open",
                        BinarySensorDeviceClass.WINDOW,
                        suffix="Fenster",
                    )
                )
            elif mode == 8 and eep == "A5-07-01":
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "movement",
                        BinarySensorDeviceClass.OCCUPANCY,
                        suffix="Belegung",
                    )
                )
            else:
                _LOGGER.warning(
                    "Unsupported F4USM61B combination mode=%s eep=%s id=%s",
                    mode,
                    eep,
                    device.get("id"),
                )
            continue

        if is_futh(device) and eep in {"A5-10-06", "A5-10-12"}:
            # FUTH climate/sensor profiles expose no standalone frost or
            # operating-mode binary sensors.
            continue
        if _is_futh55ed_device(device):
            mode = _futh55ed_mode(device)
            if mode == "two_point" and eep == "A5-38-08":
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "state",
                        None,
                        suffix="Heizanforderung",
                    )
                )
            elif mode == "fhk" and eep == "A5-10-06" and not is_ftr_temperature_device(device):
                # FTR dials use a nominal 8 C frost-symbol setpoint, not
                # a transmitted frost-protection state. Preserve this legacy
                # entity only for non-FTR controllers with distinct semantics.
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "frost_protection",
                        None,
                        suffix="Frostschutz",
                    )
                )
            elif mode == "fks_kp" and eep == "A5-20-01":
                entities.append(EltakoYamlBinarySensor(gateway, device, "summer_mode", None, suffix="Sommerbetrieb"))
            continue

        if _is_ffg7b_device(device):
            # Both open and tilted mean the window is not fully closed. The
            # enum sensor on the sensor platform preserves the exact position.
            entities.append(
                EltakoYamlBinarySensor(
                    gateway,
                    device,
                    "open",
                    BinarySensorDeviceClass.WINDOW,
                    suffix="Fenster offen",
                )
            )
            continue

        if eep == "A5-30-03":
            if _is_frwb_device(device):
                # FRWB: DB1 0x0F = Rauchalarm, DB1 0x1F = kein Alarm.
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "smoke_alarm",
                        BinarySensorDeviceClass.SMOKE,
                        suffix="Rauchalarm",
                    )
                )
            else:
                # FSM60B Betriebsart 3: ausschließlich Wasseralarm.
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "moisture",
                        BinarySensorDeviceClass.MOISTURE,
                        suffix="Wasseralarm",
                    )
                )
        elif eep == "A5-30-01":
            # Keep the existing contact entity and its unique ID unchanged.
            entities.append(
                EltakoYamlBinarySensor(
                    gateway,
                    device,
                    "open",
                    BinarySensorDeviceClass.OPENING,
                    suffix="Kontakt offen",
                )
            )
            if is_fsm60b_mode4(device):
                # HA BinarySensorDeviceClass.BATTERY: ON means battery LOW.
                entities.append(
                    EltakoYamlBinarySensor(
                        gateway,
                        device,
                        "battery_low",
                        BinarySensorDeviceClass.BATTERY,
                        suffix="Batterie niedrig",
                    )
                )
        elif eep in ("A5-07-01", "A5-08-01") and platform in ("sensor", "binary_sensor"):
            # FBH/FBHT uses one telegram for the physical movement state in both
            # FBH mode (A5-08-01) and TF mode (A5-07-01). Do not route these
            # profiles through the generic binary-sensor key "pressed".
            entities.append(EltakoYamlBinarySensor(gateway, device, "movement", BinarySensorDeviceClass.MOTION, suffix="Bewegung"))
        elif eep == "F6-01-01" and platform == "binary_sensor":
            # FNSN55EB/FNS65EB: expose the documented proximity state directly.
            # EEDTOY currently exports device_class: presence. Home Assistant
            # versions without a PRESENCE enum fall back to OCCUPANCY.
            presence_class = _device_class_from_yaml(device.get("device_class"))
            if presence_class is None:
                presence_class = getattr(BinarySensorDeviceClass, "PRESENCE", BinarySensorDeviceClass.OCCUPANCY)
            fnsn_entity = EltakoYamlBinarySensor(
                gateway,
                device,
                "presence",
                presence_class,
                suffix="Näherung",
            )
            # Custom state labels override Home Assistant's generic presence
            # wording (Zuhause/Abwesend) for this proximity detector.
            fnsn_entity._attr_translation_key = "fnsn_detection"
            if hasattr(fnsn_entity, "_attr_name"):
                del fnsn_entity._attr_name
            entities.append(fnsn_entity)
        elif platform == "binary_sensor":
            if eep == "F6-02-01" and not _explicit_device_type(device):
                # Legacy YAML without model identity: retain the previous
                # four-position fallback for generic F6-02-01 rockers.
                entities.extend(_rocker_position_entities(gateway, device))
            else:
                device_class = _device_class_from_yaml(device.get("device_class")) or _device_class_for_eep(eep)
                key = "open" if device_class in (BinarySensorDeviceClass.DOOR, BinarySensorDeviceClass.WINDOW, BinarySensorDeviceClass.OPENING) else "pressed"
                entities.append(EltakoYamlBinarySensor(gateway, device, key, device_class))
        elif platform == "sensor" and eep == "A5-13-01":
            entities.append(EltakoYamlBinarySensor(gateway, device, "rain", BinarySensorDeviceClass.MOISTURE, suffix="Regen"))
        elif eep == "A5-20-01":
            entities.extend(_a5_20_01_status_entities(gateway, device))

    if not devices and not entities:
        entities.extend(
            [
                EltakoBinaryValueSensor(gateway, "debug", "Last Movement", "movement", BinarySensorDeviceClass.MOTION),
                EltakoBinaryValueSensor(gateway, "debug", "Last Contact", "open", BinarySensorDeviceClass.DOOR),
            ]
        )

    _remove_obsolete_wall_rocker_binary_entities(hass, entry, devices)
    _remove_obsolete_frw_rocker_binary_entities(hass, entry, devices)
    _remove_obsolete_ftr_frost_binary_entities(hass, entry, devices)

    _LOGGER.info(
        "ELTAKO binary_sensor setup entry=%s imported_devices=%s binary_entities=%s",
        entry.entry_id,
        len(devices) if isinstance(devices, list) else 0,
        len(entities),
    )
    async_add_entities(entities)




def _remove_obsolete_ftr_frost_binary_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove only obsolete FTR frost flags from this integration entry.

    The thermostat's frost dial marking indicates an 8 C setpoint, not a
    boolean frost state. Include legacy per-gateway entity keys to clean up
    already registered helper entities after upgrading, without affecting
    non-FTR controllers or any other integration.
    """
    registry = er.async_get(hass)
    obsolete_unique_ids = set()
    for device in devices or []:
        if not is_ftr_temperature_device(device):
            continue
        for base in {device_key(device), legacy_device_key(device)}:
            # Only the device key/suffix is normalized by EltakoYamlEntity.
            # The HA config entry ID is case-sensitive (typically an ULID).
            suffix = f"{base}_Frostschutz".lower().replace(" ", "_").replace("/", "_")
            unique_id = f"{DOMAIN}_{entry.entry_id}_{suffix}"
            obsolete_unique_ids.add(unique_id)
            obsolete_unique_ids.add(unique_id.lower())
    for unique_id in sorted(obsolete_unique_ids):
        entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)
        if entity_id is None:
            continue
        entity = registry.async_get(entity_id)
        if (
            entity is None
            or entity.platform != DOMAIN
            or entity.config_entry_id != entry.entry_id
        ):
            continue
        try:
            registry.async_remove(entity_id)
            _LOGGER.info("Removed obsolete FTR frost-state helper %s", entity_id)
        except Exception:
            _LOGGER.exception("Unable to remove obsolete FTR frost-state helper %s", entity_id)


def _remove_obsolete_frw_rocker_binary_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove only legacy FRW button rows, keeping actual FT55 rockers intact."""
    registry = er.async_get(hass)
    suffixes = (*ROCKER_POSITION_LABELS.values(), "Taster gedrückt", "Taste oben", "Taste unten")
    for device in devices or []:
        if not isinstance(device, dict) or not is_legacy_frw_device(device):
            continue
        for base in {device_key(device), legacy_device_key(device)}:
            # Old fallback could also expose one unsuffixed 'pressed' binary sensor.
            candidates = [f"{DOMAIN}_{entry.entry_id}_{base}"]
            candidates.extend(
                f"{DOMAIN}_{entry.entry_id}_{base}_{suffix}".lower().replace(" ", "_").replace("/", "_")
                for suffix in suffixes
            )
            for unique_id in candidates:
                entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)
                if entity_id:
                    entity_entry = registry.async_get(entity_id)
                    if (entity_entry is None or entity_entry.platform != DOMAIN
                            or entity_entry.config_entry_id != entry.entry_id):
                        continue
                    try:
                        registry.async_remove(entity_id)
                    except Exception:
                        _LOGGER.exception("Failed to remove obsolete FRW rocker entity %s", entity_id)


def _remove_obsolete_wall_rocker_binary_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove the obsolete unsuffixed generic wall-rocker binary sensor."""
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    for device in devices or []:
        if not isinstance(device, dict):
            continue
        if normalize_eep(device.get("eep")) != "F6-02-01":
            continue
        if _explicit_device_type(device) and not _is_wall_rocker_device(device):
            continue
        known_unique_ids = {
            f"{DOMAIN}_{entry.entry_id}_{device_key(device)}".lower(),
            f"{DOMAIN}_{entry.entry_id}_{legacy_device_key(device)}".lower(),
        }
        for entity_entry in list(registry.entities.values()):
            if getattr(entity_entry, "config_entry_id", None) != entry.entry_id:
                continue
            if not str(getattr(entity_entry, "entity_id", "")).startswith("binary_sensor."):
                continue
            if getattr(entity_entry, "platform", None) != DOMAIN:
                continue
            unique_id = str(getattr(entity_entry, "unique_id", "") or "").lower()
            if unique_id not in known_unique_ids:
                continue
            try:
                registry.async_remove(entity_entry.entity_id)
                _LOGGER.info("Removed obsolete generic wall-rocker entity %s", entity_entry.entity_id)
            except Exception:
                _LOGGER.exception("Failed to remove obsolete wall-rocker entity %s", entity_entry.entity_id)


def _a5_20_01_status_entities(gateway, device: dict[str, Any]) -> list[BinarySensorEntity]:
    return [
        EltakoYamlBinarySensor(gateway, device, "battery_low", BinarySensorDeviceClass.BATTERY, suffix="Batterie niedrig"),
        EltakoYamlBinarySensor(gateway, device, "window_open", BinarySensorDeviceClass.WINDOW, suffix="Fenster offen"),
        EltakoYamlBinarySensor(gateway, device, "contact_open", BinarySensorDeviceClass.OPENING, suffix="Kontakt offen"),
        EltakoYamlBinarySensor(gateway, device, "actuator_obstructed", BinarySensorDeviceClass.PROBLEM, suffix="Ventil blockiert"),
        EltakoYamlBinarySensor(gateway, device, "temperature_sensor_failure", BinarySensorDeviceClass.PROBLEM, suffix="Temperaturfehler"),
    ]

def _gateway_binary_entities(gateway) -> list[BinarySensorEntity]:
    return [
        EltakoGatewayBinarySensor(gateway, "Connected", "connected", BinarySensorDeviceClass.CONNECTIVITY),
        EltakoGatewayBinarySensor(gateway, "Auto Connect Enabled", "auto_connect_enabled", None),
    ]


class EltakoGatewayBinarySensor(EltakoGatewayEntity, BinarySensorEntity):
    def __init__(self, gateway, name: str, key: str, device_class: BinarySensorDeviceClass | None) -> None:
        super().__init__(gateway, name, key)
        self.key = key
        self._attr_device_class = device_class
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def is_on(self):
        if self.key == "connected":
            return self.gateway.is_connected
        if self.key == "auto_connect_enabled":
            return bool(getattr(self.gateway, "auto_connect_enabled", True))
        return None

    def _handle_telegram(self, telegram) -> None:
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()



ROCKER_POSITION_LABELS = {
    "left_top": "Taste oben links",
    "right_top": "Taste oben rechts",
    "left_bottom": "Taste unten links",
    "right_bottom": "Taste unten rechts",
}


def _f4usm61b_channel_number(device: dict[str, Any]) -> int | None:
    """Return the EEDTOY channel number for a F4USM61B YAML row."""
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    for key in ("channel", "channel_number", "channel_index"):
        value = device.get(key, raw.get(key))
        try:
            channel = int(value)
        except (TypeError, ValueError):
            continue
        if channel in {1, 2}:
            return channel

    text = " ".join(str(value or "") for value in (device.get("name"), raw.get("name"))).lower()
    if "kanal 1" in text or "channel 1" in text:
        return 1
    if "kanal 2" in text or "channel 2" in text:
        return 2
    return None


def _f4usm61b_input_entities(
    gateway,
    device: dict[str, Any],
    inputs: tuple[tuple[int, int], ...],
) -> list[BinarySensorEntity]:
    return [
        EltakoF4USM61BInputBinarySensor(gateway, device, input_number, telegram_code)
        for input_number, telegram_code in inputs
    ]


def _rocker_position_entities(gateway, device: dict[str, Any]) -> list[BinarySensorEntity]:
    if _is_two_channel_wall_rocker(device):
        entities: list[BinarySensorEntity] = [
            EltakoRockerPositionBinarySensor(
                gateway,
                device,
                ("left_top", "right_top"),
                "Taste oben",
                translation_key="rocker_top",
            ),
            EltakoRockerPositionBinarySensor(
                gateway,
                device,
                ("left_bottom", "right_bottom"),
                "Taste unten",
                translation_key="rocker_bottom",
            ),
        ]
    else:
        entities = [
            EltakoRockerPositionBinarySensor(gateway, device, position, label)
            for position, label in ROCKER_POSITION_LABELS.items()
        ]
    entities.append(EltakoRockerAnyPressedBinarySensor(gateway, device))
    return entities

def _device_class_from_yaml(value: Any) -> BinarySensorDeviceClass | None:
    """Return a Home Assistant binary-sensor device class from YAML.

    EEDTOY can export device_class for manually added devices.  Prefer the
    explicit YAML value over the EEP fallback so FTK/FTKE can be window/door
    as selected and special profiles such as FSM60B BA3 can be moisture.
    """
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    try:
        return BinarySensorDeviceClass(text)
    except ValueError:
        return getattr(BinarySensorDeviceClass, text.upper(), None)


def _device_class_for_eep(eep: str) -> BinarySensorDeviceClass | None:
    if eep == "F6-10-00":
        return BinarySensorDeviceClass.DOOR
    if eep == "D5-00-01":
        return BinarySensorDeviceClass.DOOR
    if eep == "F6-01-01":
        return getattr(BinarySensorDeviceClass, "PRESENCE", BinarySensorDeviceClass.OCCUPANCY)
    if eep in ("F6-02-01",):
        return None
    return None



class EltakoFTS14EMInputBinarySensor(EltakoYamlEntity, BinarySensorEntity):
    """One binary entity for one FTS14EM bus ID/input."""

    def __init__(self, gateway, device: dict[str, Any]) -> None:
        input_number = device.get("input_number")
        if input_number is None and isinstance(device.get("raw"), dict):
            input_number = device["raw"].get("input_number")
        try:
            entity_name = f"E{int(input_number)}"
        except (TypeError, ValueError):
            entity_name = str(device.get("name") or "Eingang")
        super().__init__(gateway, device, name=entity_name)
        self._state = None
        self._inverted = _fts14em_inverted(device)
        self._attr_device_class = _device_class_from_yaml(device.get("device_class"))
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def is_on(self):
        return self._state

    @property
    def extra_state_attributes(self):
        attrs = dict(super().extra_state_attributes or {})
        raw = self.device_config.get("raw") if isinstance(self.device_config.get("raw"), dict) else {}
        attrs.update({
            "input_number": self.device_config.get("input_number", raw.get("input_number")),
            "operating_mode": self.device_config.get("operating_mode", raw.get("operating_mode", "UT")),
            "id_range": self.device_config.get("id_range", raw.get("id_range")),
            "base_id": self.device_config.get("base_id", raw.get("base_id")),
            "inverted": self._inverted,
        })
        return attrs

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return
        if "pressed" not in telegram.decoded:
            return
        active = bool(telegram.decoded["pressed"])
        self._state = not active if self._inverted else active
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()

class EltakoYamlBinarySensor(EltakoYamlEntity, BinarySensorEntity):
    def __init__(
        self,
        gateway,
        device: dict[str, Any],
        key: str,
        device_class: BinarySensorDeviceClass | None,
        suffix: str | None = None,
        inverted: bool = False,
    ) -> None:
        super().__init__(gateway, device, suffix=suffix)
        self.key = key
        translation_key = _BINARY_SENSOR_SUFFIX_TRANSLATION_KEYS.get(
            str(suffix or "")
        ) or _BINARY_SENSOR_TRANSLATION_KEYS.get(key)
        if translation_key:
            # Preserve unique_id/entity_id; translate only the visible name.
            self._attr_translation_key = translation_key
            # EltakoBaseEntity creates _attr_name. Home Assistant only consults
            # translation_key when _attr_name is absent, not when it is None.
            if hasattr(self, "_attr_name"):
                del self._attr_name
        # Preserve FUTH functional labels if HA's custom translations have
        # not loaded after replacing an offline integration build.
        if _is_futh55ed_device(device) and normalize_eep(device.get("eep")) in {"A5-10-06", "A5-10-12"}:
            if suffix in {"Frostschutz", "Heizanforderung", "Sommerbetrieb"}:
                self._attr_name = display_label(gateway, suffix)
                self._attr_translation_key = None
        self._inverted = bool(inverted)
        self._state = None
        self._attr_device_class = device_class
        self._mode8_reset_task: asyncio.Task | None = None
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None:
            return
        if last_state.state == "on":
            self._state = True
        elif last_state.state == "off":
            self._state = False

    @property
    def is_on(self):
        return self._state

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return

        # FSM60B BA2's 0x70/0x50 are latched ON/OFF commands, not
        # pressed/released booleans. Some historical YAML imports contain the
        # BA2 model only in the technical profile_key (not operating_mode).
        # The distinct BA2 RPS codes also allow a safe fallback when the mode
        # is unspecified; BA1 sends 0x10/0x00 and keeps its working logic.
        if self.key == "pressed" and is_fsm60b_rocker(self.device_config):
            decoded = telegram.decoded or {}
            if decoded.get("tx_echo") or decoded.get("org") not in ("0x05", 0x05, None):
                return
            action = decoded.get("button_action", decoded.get("value"))
            explicit_mode = fsm60b_rocker_mode(self.device_config)
            if explicit_mode == 2 or explicit_mode is None:
                state = fsm60b_mode2_rps_state(action)
                if state is not None:
                    if self._state != state:
                        self._state = state
                        self.schedule_update_ha_state()
                    return
                if explicit_mode == 2:
                    # No state change on BA2 releases or unrelated RPS codes.
                    return
            # Explicit BA1 or BA1-compatible unknown mode: fall through to
            # existing momentary pressed/released behavior.

        # F4USM61B mode 8 (A5-07-01) sends while E1/E3 is occupied but no
        # separate clear telegram. Each channel entity owns an independent
        # watchdog. A new matching telegram restarts only that entity's timer.
        if (
            _is_f4usm61b_device(self.device_config)
            and _f4usm61b_mode(self.device_config) == 8
            and self.key == "movement"
        ):
            # Mode 8 must react only to a real A5-07-01 movement data telegram.
            # Learn/query frames use the same sender ID and must never arm the
            # 65-second occupancy watchdog.
            if telegram.decoded.get("learn_telegram") or telegram.decoded.get("learn"):
                return

            movement = telegram.decoded.get("movement")
            if movement is None:
                data_hex = str(telegram.decoded.get("data_hex") or "").replace("-", "")
                try:
                    payload = bytes.fromhex(data_hex)
                except ValueError:
                    payload = b""
                if len(payload) == 4 and (payload[3] & 0x08):
                    movement = payload[2] in (0xC8, 0xFF)

            if movement is not True:
                return

            self._state = True
            self.async_write_ha_state()

            if self._mode8_reset_task is not None and not self._mode8_reset_task.done():
                self._mode8_reset_task.cancel()
                event_type = "occupancy_reset_restarted"
            else:
                event_type = "occupancy_reset_scheduled"

            diagnostic_event(
                self.hass,
                event_type,
                level="debug",
                gateway=getattr(self.gateway, "gateway_type", None),
                device_id=self.device_config.get("id"),
                device_name=self.device_config.get("name"),
                operating_mode=8,
                delay_seconds=65,
            )

            async def _reset_mode8() -> None:
                try:
                    await asyncio.sleep(65)
                except asyncio.CancelledError:
                    return
                self._mode8_reset_task = None
                self._state = False
                self.async_write_ha_state()
                diagnostic_event(
                    self.hass,
                    "occupancy_reset_completed",
                    level="info",
                    gateway=getattr(self.gateway, "gateway_type", None),
                    device_id=self.device_config.get("id"),
                    device_name=self.device_config.get("name"),
                    operating_mode=8,
                    state="frei",
                )

            self._mode8_reset_task = self.hass.async_create_task(
                _reset_mode8(),
                name=f"eltako_f4usm61b_mode8_reset_{self.device_config.get('id', 'unknown')}",
            )
            return

        if (
            (is_fsm60b_mode3(self.device_config) and self.key == "moisture")
            or (is_fsm60b_mode4(self.device_config) and self.key in {"open", "battery_low"})
        ) and (
            telegram.decoded.get("learn")
            or telegram.decoded.get("learn_telegram")
            or telegram.decoded.get("ignored")
        ):
            # No contact/moisture/battery changes from teach-in or invalid data.
            return
        if _is_ffg7b_device(self.device_config):
            enrich_ffg7b_decoded(telegram.decoded)
        if self.key not in telegram.decoded:
            return
        state = bool(telegram.decoded[self.key])

        # F4USM61B modes 3, 4, 6 and 7 are decoded exclusively from
        # operating_mode and the measured telegram values.  A generic
        # ``inverted`` flag is intentionally ignored for this device family.
        if _is_f4usm61b_device(self.device_config):
            mode = _f4usm61b_mode(self.device_config)

            if mode in {3, 6} and self.key == "movement":
                raw_state = telegram.decoded.get("motion_raw")
                try:
                    if isinstance(raw_state, str):
                        raw_state = int(raw_state, 16)
                    elif raw_state is not None:
                        raw_state = int(raw_state)
                except (TypeError, ValueError):
                    raw_state = None

                if raw_state == 0x0D:
                    # The F4USM61B already inverts its transmitted status in
                    # mode 6. Interpret A5-08-01 status normally in both modes;
                    # otherwise mode 6 is inverted twice.
                    state = True
                elif raw_state == 0x0F:
                    state = False
                else:
                    _LOGGER.debug(
                        "Ignoring unsupported F4USM61B motion value mode=%s raw=%r id=%s",
                        mode,
                        raw_state,
                        self.device_config.get("id"),
                    )
                    return

            elif mode in {4, 7} and self.key == "open":
                raw_state = telegram.decoded.get("contact_raw")
                try:
                    if isinstance(raw_state, str):
                        raw_state = int(raw_state, 16)
                    elif raw_state is not None:
                        raw_state = int(raw_state)
                except (TypeError, ValueError):
                    raw_state = None

                if raw_state == 0x08:
                    # Mode 4: input idle = open. Mode 7: input active = open.
                    # Both produce the HA state "open" for telegram 0x08.
                    state = True
                elif raw_state == 0x09:
                    # Mode 4: input active = closed. Mode 7: input idle = closed.
                    state = False
                else:
                    _LOGGER.debug(
                        "Ignoring unsupported F4USM61B contact value mode=%s raw=%r id=%s",
                        mode,
                        raw_state,
                        self.device_config.get("id"),
                    )
                    return
        elif self._inverted:
            state = not state

        self._state = state
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._mode8_reset_task is not None and not self._mode8_reset_task.done():
            self._mode8_reset_task.cancel()
            self._mode8_reset_task = None
        if self._remove_listener:
            self._remove_listener()


class EltakoBinaryValueSensor(EltakoBaseEntity, BinarySensorEntity):
    def __init__(self, gateway, sender_id: str, name: str, key: str, device_class: BinarySensorDeviceClass | None) -> None:
        super().__init__(gateway, sender_id, name)
        self.key = key
        self._state = None
        self._attr_device_class = device_class
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def is_on(self):
        return self._state

    def _handle_telegram(self, telegram) -> None:
        if self.key not in telegram.decoded:
            return
        self._state = bool(telegram.decoded[self.key])
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()


class EltakoF4USM61BInputBinarySensor(EltakoYamlEntity, BinarySensorEntity):
    """Momentary input entity for F4USM61B operating modes 1 and 5."""

    def __init__(
        self,
        gateway,
        device: dict[str, Any],
        input_number: int,
        telegram_code: int,
    ) -> None:
        super().__init__(gateway, device, suffix=f"Eingang E{input_number}")
        self._attr_translation_key = "input"
        self._attr_translation_placeholders = {"input": str(input_number)}
        if hasattr(self, "_attr_name"):
            del self._attr_name
        self._telegram_code = int(telegram_code)
        self._state = False
        self._attr_device_class = None
        self._attr_icon = "mdi:gesture-tap-button"
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def is_on(self):
        return self._state

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return
        value = telegram.decoded.get("button_action")
        if value is None:
            return
        try:
            value = int(value)
        except (TypeError, ValueError):
            return

        if value == 0x00:
            new_state = False
        elif value == self._telegram_code:
            new_state = True
        else:
            # A different input of the same sender was pressed.
            new_state = False

        if new_state == self._state:
            return
        self._state = new_state
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()


class EltakoRockerPositionBinarySensor(EltakoYamlEntity, BinarySensorEntity):
    """Binary sensor for one physical position of an ELTAKO rocker button."""

    def __init__(
        self,
        gateway,
        device: dict[str, Any],
        position: str | tuple[str, ...],
        label: str,
        *,
        translation_key: str | None = None,
    ) -> None:
        super().__init__(gateway, device, suffix=label)
        positions = (position,) if isinstance(position, str) else tuple(position)
        self._positions = frozenset(positions)
        self._attr_translation_key = translation_key or f"rocker_{positions[0]}"
        if hasattr(self, "_attr_name"):
            del self._attr_name
        self._state = False
        self._attr_device_class = None
        self._attr_icon = "mdi:gesture-tap-button"
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def is_on(self):
        return self._state

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return

        position = telegram.decoded.get("button_position")
        pressed = bool(telegram.decoded.get("pressed", False))
        if not position:
            return

        if position == "released" or not pressed:
            if self._state:
                self._state = False
                self.schedule_update_ha_state()
            return

        new_state = position in self._positions
        if new_state == self._state:
            return
        self._state = new_state
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()


class EltakoRockerAnyPressedBinarySensor(EltakoYamlEntity, BinarySensorEntity):
    """Aggregate rocker state: on while any physical rocker position is held."""

    def __init__(self, gateway, device: dict[str, Any]) -> None:
        super().__init__(gateway, device, suffix="Taster gedrückt")
        self._attr_translation_key = "rocker_pressed"
        if hasattr(self, "_attr_name"):
            del self._attr_name
        self._state = False
        self._attr_device_class = None
        self._attr_icon = "mdi:gesture-tap-hold"
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def is_on(self):
        return self._state

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return
        if "pressed" not in telegram.decoded:
            return

        new_state = bool(telegram.decoded.get("pressed", False))
        if new_state == self._state:
            return
        self._state = new_state
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()


class EltakoFhk61URelayFeedback(EltakoYamlEntity, BinarySensorEntity):
    """Physical relay feedback; never guessed from the HVAC operating mode."""

    _attr_device_class = BinarySensorDeviceClass.POWER
    _attr_icon = "mdi:electric-switch"
    _attr_should_poll = False

    def __init__(self, gateway, device: dict[str, Any]) -> None:
        super().__init__(gateway, device, suffix="Relais")
        self._attr_is_on = None
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    def _handle_telegram(self, telegram) -> None:
        decoded = telegram.decoded or {}
        # A controller TX echo may carry the logical actuator ID; only a
        # *physical* FHK61U reply from its Unique-ID is a relay confirmation.
        if str(decoded.get("physical_sender_id") or "").upper() != str(
            self.device_config.get("id") or ""
        ).upper():
            return
        if decoded.get("direction") == "to_actuator" or decoded.get("tx_echo"):
            return
        if decoded.get("fhk61_feedback_type") != "relay":
            return
        relay_on = decoded.get("fhk61_relay_on")
        if not isinstance(relay_on, bool):
            return
        self._attr_is_on = relay_on
        self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener is not None:
            self._remove_listener()
            self._remove_listener = None
        await super().async_will_remove_from_hass()
