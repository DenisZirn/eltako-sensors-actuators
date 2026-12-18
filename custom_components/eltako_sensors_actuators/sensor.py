from __future__ import annotations

from .localization import display_label

from .model_identity import device_identity_text, technical_device_type, is_model, is_fbht_temperature_profile, has_ftkb_battery_profile

import logging
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
try:
    from homeassistant.components.sensor import SensorStateClass
except Exception:  # pragma: no cover
    SensorStateClass = None
from homeassistant.const import UnitOfElectricPotential, UnitOfTemperature
try:
    from homeassistant.const import PERCENTAGE
except Exception:  # pragma: no cover
    PERCENTAGE = "%"
try:
    from homeassistant.const import UnitOfRatio
    CONCENTRATION_PARTS_PER_BILLION = UnitOfRatio.PARTS_PER_BILLION
    CONCENTRATION_PARTS_PER_MILLION = UnitOfRatio.PARTS_PER_MILLION
except Exception:  # pragma: no cover - older HA compatibility
    CONCENTRATION_PARTS_PER_BILLION = "ppb"
    CONCENTRATION_PARTS_PER_MILLION = "ppm"
try:
    from homeassistant.const import UnitOfEnergy
    KWH_UNIT = UnitOfEnergy.KILO_WATT_HOUR
except Exception:  # pragma: no cover
    KWH_UNIT = "kWh"

try:
    from homeassistant.const import UnitOfPower
    WATT_UNIT = UnitOfPower.WATT
except Exception:  # pragma: no cover
    WATT_UNIT = "W"

try:
    from homeassistant.const import UnitOfSpeed
    KPH_UNIT = UnitOfSpeed.KILOMETERS_PER_HOUR
except Exception:  # pragma: no cover
    KPH_UNIT = "km/h"

try:
    from homeassistant.const import UnitOfIlluminance
    LUX_UNIT = UnitOfIlluminance.LUX
except ImportError:
    try:
        from homeassistant.const import LIGHT_LUX
        LUX_UNIT = LIGHT_LUX
    except ImportError:
        LUX_UNIT = "lx"

from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers import entity_registry as er
try:
    from homeassistant.util import dt as dt_util
except Exception:  # pragma: no cover
    dt_util = None
try:
    from homeassistant.util import slugify
except Exception:  # pragma: no cover
    import re

    def slugify(value):
        return re.sub(r"[^a-z0-9_]+", "_", str(value or "").lower()).strip("_")

from .futh_profiles import is_futh, normalize_futh_devices, futh_temperature_channel
from .fsm60b import is_fsm60b_mode4
from .const import CONF_DEVICES, DOMAIN
from .bus.eep_a5_09_04 import decode_a5_09_04
from .device_profiles import is_eltako_illuminance_device, is_legacy_frw_device
from .room_temperature import is_fks_sv_device
from .ftr_profiles import is_ftr_temperature_device, ftr_has_night_setback
from .bus.eep_ffg7b import enrich_ffg7b_decoded
from .entity_base import (
    EltakoBaseEntity,
    EltakoGatewayEntity,
    EltakoYamlEntity,
    _is_flgtf_device,
    _is_ffg7b_device,
    _is_frwb_device,
    _is_fts14em_device,
    _f4usm61b_mode,
    _f4usm61b_physical_unique_id,
    _is_f4usm61b_device,
    _is_fae14lpr_device,
    _futh55ed_mode,
    _is_futh55ed_device,
    _flgtf_device_base_id,
    _strip_flgtf_suffix,
    device_key,
    legacy_device_key,
    normalize_eep,
    normalize_platform,
)

_LOGGER = logging.getLogger(__name__)

VOC_DEVICE_CLASS = getattr(
    SensorDeviceClass,
    "VOLATILE_ORGANIC_COMPOUNDS_PARTS",
    getattr(SensorDeviceClass, "VOLATILE_ORGANIC_COMPOUNDS", None),
)
CO2_DEVICE_CLASS = getattr(SensorDeviceClass, "CO2", None)

_ROCKER_POSITION_ALIASES = {
    "oben links": "left_top",
    "oben rechts": "right_top",
    "unten links": "left_bottom",
    "unten rechts": "right_bottom",
    "losgelassen": "released",
    "released": "released",
    "left_top": "left_top",
    "right_top": "right_top",
    "left_bottom": "left_bottom",
    "right_bottom": "right_bottom",
}

def _normalize_rocker_position(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    return _ROCKER_POSITION_ALIASES.get(value.strip().casefold(), value)

_SENSOR_TRANSLATION_KEYS = {
    "last_seen": "last_message",
    "button_label_de": "pressed_button",
    "button_position": "button_position",
    "signal_code": "signal_code",
    "dawn_sensor": "dawn",
    "sun_west": "brightness_west",
    "sun_south": "brightness_south",
    "sun_east": "brightness_east",
    "temperature": "temperature",
    "wind_speed": "wind_speed",
    "energy_total": "energy_total",
    "current_power": "current_power",
    "brightness": "brightness",
    "movement_detection_mode": "movement_detection",
    "battery_voltage": "battery_voltage",
    "voltage": "voltage",
    "target_temperature": "target_temperature",
    "hvac_mode": "operating_mode",
    "humidity": "humidity",
    "tvoc": "tvoc",
    "carbon_dioxide": "co2",
    "target_temperature_command": "target_temperature_command",
    "valve_position_command": "valve_position_command",
    "room_temperature_command": "room_temperature_command",
    "control_raw": "control_raw",
    "valve_position": "valve_position",
    "night_setback_k": "night_setback",
    "frw_status": "frw_status",
}

def _is_fbht_device(device: dict[str, Any]) -> bool:
    return is_fbht_temperature_profile(device)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    data = {**entry.data, **entry.options}
    gateway = hass.data[DOMAIN][entry.entry_id]
    devices = normalize_futh_devices(data.get(CONF_DEVICES) or [])

    entities: list[SensorEntity] = _gateway_status_entities(gateway)
    f4usm61b_battery_ids: set[str] = set()

    # FLGTF is one physical device that transmits two EEPs from two EnOcean
    # addresses (TVOC on A5-09-0C and temperature/humidity on A5-04-02).
    # Build one shared "Letztes Telegramm" entity per physical FLGTF instead
    # of one timestamp entity for each profile/address.
    flgtf_groups: dict[str, list[dict[str, Any]]] = {}
    for candidate in devices:
        if not isinstance(candidate, dict) or not _is_flgtf_device(candidate):
            continue
        base_id = _flgtf_device_base_id(candidate) or str(candidate.get("id") or "").upper()
        if base_id:
            flgtf_groups.setdefault(base_id, []).append(candidate)

    for device in devices:
        if not isinstance(device, dict):
            continue
        platform = normalize_platform(device.get("platform"))
        eep = normalize_eep(device.get("eep"))

        # Add one passive EnOcean-ID/address sensor to every imported YAML
        # device, independent of its Home Assistant platform. It is purely
        # diagnostic and must not affect telegram RX/TX paths.
        if device.get("id") and not device.get("futh_auto_hygrostat"):
            entities.append(EltakoDeviceAddressSensor(gateway, device))

        if is_legacy_frw_device(device):
            # Old FRW exposes its user-facing state only through the dedicated
            # smoke and battery binary sensors in binary_sensor.py.
            continue

        # In modes 1, 2, 4, 5 and 7 the F4USM61B battery telegram is sent
        # separately from the physical sender ID using A5-07-01. EEDTOY
        # exports that address as physical_unique_id. Create exactly one battery entity
        # per physical module even though two channel rows may reference it.
        if _is_f4usm61b_device(device) and _f4usm61b_mode(device) in {1, 2, 4, 5, 7}:
            physical_unique_id = _f4usm61b_physical_unique_id(device)
            if physical_unique_id and physical_unique_id not in f4usm61b_battery_ids:
                f4usm61b_battery_ids.add(physical_unique_id)
                entities.append(EltakoF4USM61BBatterySensor(gateway, device, physical_unique_id))

        # F4USM61B mode 2 uses A5-38-08 for its two switching channels.
        # Add a passive per-channel receive timestamp for the Diagnose section;
        # the binary_sensor platform remains solely responsible for switching state.
        if (
            _is_f4usm61b_device(device)
            and _f4usm61b_mode(device) == 2
            and eep == "A5-38-08"
        ):
            entities.append(
                EltakoYamlValueSensor(
                    gateway,
                    device,
                    "last_seen",
                    "Letztes Telegramm",
                    None,
                    None,
                )
            )

        if _is_fae14lpr_device(device) and eep == "F6-02-01":
            entities.append(EltakoFAE14LPRModeSensor(gateway, device))
            continue

        if _is_ffg7b_device(device):
            entities.extend(_ffg7b_entities(gateway, device))
            continue

        # Older EEDTOY FTR rows may omit room_controller_mode altogether.
        # Their sensor EEP plus concrete FTR model is sufficient to create
        # temperature entities. Explicit non-FHK configurations remain intact.
        if is_ftr_temperature_device(device) and _futh55ed_mode(device) in {"", "fhk"}:
            entities.extend(_a5_10_06_entities(gateway, device))
            continue

        if is_futh(device) and eep in {"A5-10-06", "A5-10-12"}:
            if eep == "A5-10-12" and platform == "sensor":
                entities.extend(_futh55ed_hygrostat_entities(gateway, device))
            elif eep == "A5-10-06":
                # Keep v0.1.169 sensor identities for existing installations.
                # New climate-only installations need not duplicate measurements.
                candidates = _a5_10_06_entities(gateway, device)
                registry = er.async_get(hass)
                for candidate in candidates:
                    existing_id = registry.async_get_entity_id("sensor", DOMAIN, candidate.unique_id)
                    existing = registry.async_get(existing_id) if existing_id else None
                    if platform == "sensor" or (
                        existing is not None and existing.config_entry_id == entry.entry_id
                        and existing.platform == DOMAIN
                    ) or getattr(candidate, "key", None) == "last_seen":
                        entities.append(candidate)
                    else:
                        # Constructors register a listener even for candidates not added.
                        await candidate.async_will_remove_from_hass()
            continue

        if _is_futh55ed_device(device):
            mode = _futh55ed_mode(device)
            if mode == "fhk" and eep == "A5-10-06":
                entities.extend(_a5_10_06_entities(gateway, device))
            elif mode == "fks_kp" and eep == "A5-20-01":
                entities.extend(_futh55ed_fks_kp_entities(gateway, device))
            elif mode == "fks_hora" and eep == "A5-20-04":
                entities.extend(_futh55ed_fks_hora_entities(gateway, device))
            elif mode == "two_point" and eep == "A5-38-08":
                entities.append(EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None))
            elif mode == "hygrostat" and eep == "A5-10-12":
                entities.extend(_futh55ed_hygrostat_entities(gateway, device))
            else:
                entities.append(EltakoYamlGenericSensor(gateway, device))
            continue

        if platform == "binary_sensor":
            if _is_frwb_device(device):
                entities.append(
                    EltakoYamlValueSensor(
                        gateway,
                        device,
                        "temperature",
                        "Temperatur",
                        SensorDeviceClass.TEMPERATURE,
                        UnitOfTemperature.CELSIUS,
                        state_class="measurement",
                    )
                )
            if eep in ("F6-02-01",):
                # FTS14EM inputs already have their dedicated E1..En binary
                # entities in binary_sensor.py. Do not recreate the old generic
                # rocker helper sensors (button, position, signal code, last seen).
                raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
                declared_type = str(device.get("device_type") or raw.get("device_type") or "").strip()
                if not declared_type and not _is_fts14em_device(device) and not _is_wall_rocker_device(device):
                    entities.extend(_rocker_button_entities(gateway, device))
            elif eep == "D5-00-01":
                entities.extend(_d5_00_01_entities(gateway, device))
            elif eep == "A5-08-01":
                # Backward compatibility for older EEDTOY exports that used
                # platform: binary_sensor for FBH/FBHT. The physical device
                # carries voltage, brightness and temperature in the same frame.
                entities.extend(_a5_08_01_entities(gateway, device))
            elif eep == "A5-07-01":
                entities.extend(_a5_07_01_entities(gateway, device))
            continue

        if platform != "sensor":
            if platform == "climate" and eep == "A5-20-01":
                entities.extend(_a5_20_01_entities(gateway, device))
            continue

        if eep == "A5-13-01":
            entities.extend(_weather_entities(gateway, device))
        elif eep == "A5-12-01":
            entities.extend(_meter_entities(gateway, device))
        elif eep == "A5-08-01":
            entities.extend(_a5_08_01_entities(gateway, device))
        elif eep in ("A5-10-06", "A5-10-03") and is_ftr_temperature_device(device):
            entities.extend(_a5_10_06_entities(gateway, device))
        elif eep == "A5-10-06":
            entities.extend(_a5_10_06_entities(gateway, device))
        elif eep in ("A5-04-01", "A5-04-02", "A5-04-03"):
            entities.extend(_a5_04_entities(gateway, device))
        elif eep == "A5-09-0C":
            entities.extend(_a5_09_0c_entities(gateway, device))
        elif eep == "A5-09-04":
            entities.extend(_a5_09_04_entities(gateway, device))
        elif eep == "A5-20-01":
            entities.extend(_a5_20_01_entities(gateway, device))
        elif eep == "A5-07-01":
            entities.extend(_a5_07_01_entities(gateway, device))
        elif eep == "A5-06-01" and is_eltako_illuminance_device(device):
            # Keep the standard Helligkeit entity, now as a numeric lux sensor.
            entities.append(
                EltakoYamlValueSensor(
                    gateway, device, "brightness", "Helligkeit",
                    SensorDeviceClass.ILLUMINANCE, LUX_UNIT, state_class="measurement",
                )
            )
        else:
            entities.append(EltakoYamlGenericSensor(gateway, device))

    for group_devices in flgtf_groups.values():
        entities.append(EltakoFlgtfLastSeenSensor(gateway, group_devices))

    # Every imported device must have "Letztes Telegramm" in its Diagnose
    # section. Specialized sensors above keep their established unique_ids;
    # only create a missing timestamp entity. FLGTF and FTS14EM are physical
    # multi-sender devices, so they receive one shared timestamp per device.
    _ensure_last_telegram_diagnostics(gateway, devices, entities)

    if not devices and not entities:
        entities.extend(
            [
                EltakoValueSensor(gateway, "debug", "Last Temperature", "temperature"),
                EltakoValueSensor(gateway, "debug", "Last Brightness", "brightness"),
                EltakoValueSensor(gateway, "debug", "Last Voltage", "voltage"),
            ]
        )

    _remove_obsolete_weather_brightness_entities(hass, entry, devices)
    _remove_obsolete_d5_battery_entities(hass, entry, devices)
    _remove_obsolete_fbh_temperature_entities(hass, entry, devices)
    _remove_obsolete_gateway_path_entities(hass, entry)
    _remove_obsolete_flgtf_last_seen_entities(hass, entry, devices)
    _remove_obsolete_a5_04_03_generic_entities(hass, entry, devices)
    _remove_obsolete_fts14em_rocker_entities(hass, entry, devices)
    _remove_obsolete_wall_rocker_entities(hass, entry, devices)
    _migrate_eltako_illuminance_entities(hass, entry, devices)
    _remove_obsolete_frw_rocker_sensor_entities(hass, entry, devices)
    _remove_obsolete_fks_sv_temperature_entities(hass, entry, devices)
    _remove_obsolete_ftr_hvac_entities(hass, entry, devices)
    _migrate_a5_12_01_registry_entities(hass, entry, devices)
    _migrate_flgtf_entity_ids(hass, entry, devices)
    _remove_legacy_fsm60b_battery_percentage_entities(hass, entry, devices)
    _remove_v170_window_raw_entities(hass, entry, devices)

    _LOGGER.info(
        "ELTAKO sensor setup entry=%s imported_devices=%s sensor_entities=%s",
        entry.entry_id,
        len(devices) if isinstance(devices, list) else 0,
        len(entities),
    )
    async_add_entities(entities)




def _fts14em_physical_key(device: dict[str, Any]) -> str:
    """Group the FTS14EM YAML inputs using the same physical identity as DeviceInfo."""
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    return str(
        device.get("base_id")
        or raw.get("base_id")
        or device.get("id_range")
        or raw.get("id_range")
        or device.get("id")
        or ""
    ).strip().upper()


def _ensure_last_telegram_diagnostics(
    gateway,
    devices: list[dict[str, Any]],
    entities: list[SensorEntity],
) -> None:
    """Expose exactly one timestamp for each ordinary YAML entry.

    Never duplicate an existing device-specific last-seen implementation.
    FLGTF already has a shared two-ID sensor. FTS14EM has one physical
    module with multiple input IDs, so its timestamp is also shared.
    """
    existing_ids = {
        str(getattr(entity, "_attr_unique_id", "")).lower()
        for entity in entities
        if getattr(entity, "_attr_unique_id", None)
    }
    fts14em_groups: dict[str, list[dict[str, Any]]] = {}

    for device in devices:
        if not isinstance(device, dict) or not device.get("id") or not device.get("eep"):
            continue
        if _is_flgtf_device(device):
            continue
        if _is_fts14em_device(device):
            group_key = _fts14em_physical_key(device)
            if group_key:
                fts14em_groups.setdefault(group_key, []).append(device)
            continue

        unique_id = _yaml_entity_unique_id(gateway.entry_id, device, "Letztes Telegramm").lower()
        if unique_id in existing_ids:
            continue
        sensor = EltakoYamlValueSensor(
            gateway, device, "last_seen", "Letztes Telegramm", None, None
        )
        entities.append(sensor)
        existing_ids.add(str(sensor._attr_unique_id).lower())

    for group_key, group_devices in fts14em_groups.items():
        sensor = EltakoFTS14EMLastSeenSensor(gateway, group_devices, group_key)
        unique_id = str(sensor._attr_unique_id).lower()
        if unique_id not in existing_ids:
            entities.append(sensor)
            existing_ids.add(unique_id)


_FLGTF_ENTITY_SUFFIXES: dict[str, tuple[tuple[str, str], ...]] = {
    "A5-09-0C": (("TVOC", "tvoc"),),
    "A5-04-02": (
        ("Temperatur", "temperatur"),
        ("Luftfeuchtigkeit", "luftfeuchtigkeit"),
    ),
}


def _yaml_entity_unique_id(entry_id: str, device: dict[str, Any], suffix: str) -> str:
    base = f"{device_key(device)}_{suffix}".lower().replace(" ", "_").replace("/", "_")
    return f"{DOMAIN}_{entry_id}_{base}"


def _remove_legacy_fsm60b_battery_percentage_entities(hass, entry, devices) -> None:
    """Remove only the obsolete FSM60B BA4 percent sensor from this HA entry.

    This is deliberately limited to exact known unique IDs: do not touch
    other battery percentage sensors or other config entries.
    """
    registry = er.async_get(hass)
    for device in devices or []:
        if not is_fsm60b_mode4(device):
            continue
        candidate_ids = {
            _yaml_entity_unique_id(entry.entry_id, device, "Batterie"),
            f"{DOMAIN}_{entry.entry_id}_{legacy_device_key(device)}_batterie".lower(),
        }
        for unique_id in candidate_ids:
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
            if not entity_id:
                continue
            existing = registry.async_get(entity_id)
            if (
                existing is None
                or existing.platform != DOMAIN
                or existing.config_entry_id != entry.entry_id
            ):
                continue
            try:
                registry.async_remove(entity_id)
                _LOGGER.info("Removed obsolete FSM60B battery percentage sensor %s", entity_id)
            except Exception:
                _LOGGER.exception("Failed to remove legacy FSM60B battery sensor %s", entity_id)


def _migrate_eltako_illuminance_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Reuse the existing FAH/FHD60SB sensor ID/history when replacing raw text."""
    registry = er.async_get(hass)
    for device in devices or []:
        if not isinstance(device, dict) or not is_eltako_illuminance_device(device):
            continue
        if normalize_platform(device.get("platform")) != "sensor":
            continue
        old_unique_id = f"{DOMAIN}_{entry.entry_id}_{device_key(device)}".lower()
        new_unique_id = _yaml_entity_unique_id(entry.entry_id, device, "Helligkeit")
        old_entity = registry.async_get_entity_id("sensor", DOMAIN, old_unique_id)
        if not old_entity:
            continue
        old_entry = registry.async_get(old_entity)
        if (old_entry is None or old_entry.platform != DOMAIN
                or old_entry.config_entry_id != entry.entry_id):
            continue
        existing = registry.async_get_entity_id("sensor", DOMAIN, new_unique_id)
        try:
            if not existing:
                registry.async_update_entity(old_entity, new_unique_id=new_unique_id)
                _LOGGER.info("Migrated A5-06-01 raw brightness sensor %s to lux", old_entity)
            else:
                # The numeric sensor already exists; remove only the obsolete
                # generic raw one, never the active numeric entity.
                registry.async_remove(old_entity)
        except Exception:
            _LOGGER.exception("Failed to migrate A5-06-01 illuminance sensor %s", old_entity)


def _remove_obsolete_fks_sv_temperature_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove only the former duplicate FKS-SV temperature sensor.

    The valve's actual room temperature is exposed by its climate entity.
    Keep the valve position and last-seen diagnostic sensors, and never touch
    other integrations, gateways or unrelated A5-20-01 controllers.
    """
    registry = er.async_get(hass)
    unique_ids = {
        _yaml_entity_unique_id(entry.entry_id, device, "Temperatur")
        for device in devices or []
        if isinstance(device, dict) and is_fks_sv_device(device)
    }
    _remove_owned_legacy_sensor_entities(registry, entry, unique_ids, "duplicate FKS-SV temperature")


def _remove_obsolete_frw_rocker_sensor_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove RPS button helper entities for an explicitly identified legacy FRW."""
    registry = er.async_get(hass)
    for device in devices or []:
        if not isinstance(device, dict) or not is_legacy_frw_device(device):
            continue
        for base in {device_key(device), legacy_device_key(device)}:
            for suffix in (
                "Gedrueckte Taste",
                "Gedrückte Taste",
                "Tastenposition",
                "Signalcode",
                "Rauchmelderstatus",
            ):
                unique_id = f"{DOMAIN}_{entry.entry_id}_{base}_{suffix}".lower().replace(" ", "_").replace("/", "_")
                entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
                if entity_id:
                    entity_entry = registry.async_get(entity_id)
                    if (entity_entry is None or entity_entry.platform != DOMAIN
                            or entity_entry.config_entry_id != entry.entry_id):
                        continue
                    try:
                        registry.async_remove(entity_id)
                    except Exception:
                        _LOGGER.exception("Failed to remove legacy FRW helper %s", entity_id)


def _is_legacy_duplicated_flgtf_entity_id(entity_id: str) -> bool:
    object_id = str(entity_id or "").partition(".")[2]
    return (
        "flgtf_flgtf" in object_id
        or object_id.endswith("_tvoc_tvoc")
        or object_id.endswith("_temperatur_temperatur")
        or object_id.endswith("_luftfeuchtigkeit_luftfeuchtigkeit")
    )


def _migrate_flgtf_entity_ids(hass, entry, devices) -> None:
    """Rename only legacy auto-generated duplicated FLGTF entity IDs.

    Entity IDs are persistent in Home Assistant's entity registry. Correcting
    the runtime entity name alone therefore does not repair an already-created
    sensor.flgtf_flgtf_tvoc_tvoc. Match the stable unique ID and rename only
    known legacy duplicated IDs; deliberately customized entity IDs are left
    untouched.
    """
    registry = er.async_get(hass)
    for device in devices or []:
        if not isinstance(device, dict) or not _is_flgtf_device(device):
            continue
        eep = normalize_eep(device.get("eep"))
        suffixes = _FLGTF_ENTITY_SUFFIXES.get(eep, ())
        if not suffixes:
            continue
        device_name = _strip_flgtf_suffix(str(device.get("name") or "FLGTF"))
        device_slug = slugify(device_name) or "flgtf"
        for suffix, object_suffix in suffixes:
            unique_id = _yaml_entity_unique_id(entry.entry_id, device, suffix)
            current_entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
            if not current_entity_id or not _is_legacy_duplicated_flgtf_entity_id(current_entity_id):
                continue
            desired_entity_id = f"sensor.{device_slug}_{object_suffix}"
            if current_entity_id == desired_entity_id:
                continue
            occupied = registry.async_get(desired_entity_id)
            if occupied is not None and occupied.entity_id != current_entity_id:
                _LOGGER.warning(
                    "Cannot migrate FLGTF entity %s to %s because the target already exists",
                    current_entity_id,
                    desired_entity_id,
                )
                continue
            try:
                registry.async_update_entity(current_entity_id, new_entity_id=desired_entity_id)
                _LOGGER.info("Migrated legacy FLGTF entity ID %s to %s", current_entity_id, desired_entity_id)
            except Exception:
                _LOGGER.exception("Failed to migrate legacy FLGTF entity ID %s", current_entity_id)


class EltakoDeviceAddressSensor(EltakoYamlEntity, SensorEntity):
    """Passive diagnostic sensor showing the configured ELTAKO/EnOcean address.

    This entity must never participate in gateway send/listen logic. It exists
    only to show the actor's configured id on the Home Assistant device page.
    """

    def __init__(self, gateway, device: dict[str, Any]) -> None:
        super().__init__(gateway, device, suffix="EnOcean-ID")
        self._attr_translation_key = "enocean_id"
        if hasattr(self, "_attr_name"):
            del self._attr_name
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._attr_icon = "mdi:identifier"

    @property
    def native_value(self):
        value = self.device_config.get("id")
        return str(value).upper() if value not in (None, "") else None

def _gateway_status_entities(gateway) -> list[SensorEntity]:
    return [
        EltakoGatewayStatusSensor(gateway, "Id", "id"),
        EltakoGatewayStatusSensor(gateway, "Base Id", "base_id"),
        EltakoGatewayStatusSensor(gateway, "USB Serial", "usb_serial"),
        EltakoGatewayStatusSensor(gateway, "USB Interface", "usb_interface"),
        EltakoGatewayStatusSensor(gateway, "USB Protocol", "usb_protocol"),
        EltakoGatewayStatusSensor(gateway, "Message Delay", "message_delay"),
        EltakoGatewayStatusSensor(gateway, "Last Message Received", "last_message_received", timestamp=True),
    ]


class EltakoGatewayStatusSensor(EltakoGatewayEntity, SensorEntity):
    """Diagnostic/status sensor attached to the physical ELTAKO gateway."""

    def __init__(self, gateway, name: str, key: str, *, timestamp: bool = False) -> None:
        super().__init__(gateway, name, key)
        self.key = key
        self._timestamp = timestamp
        self._remove_listener = gateway.register_listener(self._handle_telegram)
        if timestamp:
            try:
                self._attr_device_class = SensorDeviceClass.TIMESTAMP
            except Exception:
                pass

    @property
    def native_value(self):
        if self.key == "id":
            info = getattr(self.gateway, "selected_gateway", {}) or {}
            if isinstance(info, dict) and info.get("id") is not None:
                return info.get("id")
            # Do not expose Home Assistant's opaque config-entry id as gateway id.
            # If no YAML gateway block is selected yet, the gateway id is unknown.
            return None
        if self.key == "base_id":
            return self.gateway.base_id or None
        if self.key == "serial_path":
            return self.gateway.port
        if self.key == "stable_serial_path":
            return getattr(self.gateway, "stable_serial_path", None) or self.gateway.port
        if self.key == "usb_serial":
            return getattr(self.gateway, "usb_serial", None)
        if self.key == "usb_interface":
            return getattr(self.gateway, "usb_interface", None)
        if self.key == "usb_protocol":
            return getattr(self.gateway, "usb_protocol", "ESP2")
        if self.key == "message_delay":
            return getattr(self.gateway, "message_delay", None)
        if self.key == "last_message_received":
            value = self.gateway.last_message_received
            if not value:
                return None
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except Exception:
                return value
        return None

    def _handle_telegram(self, telegram) -> None:
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()



def _rocker_identity_text(device: dict[str, Any], *, include_name: bool = False) -> str:
    # With a technical EEDTOY type, neither profile_key nor display name may
    # reclassify the device as a different rocker model.
    if not isinstance(device, dict):
        return ""
    if include_name and not technical_device_type(device):
        return device_identity_text(device)
    return device_identity_text(device)


def _is_wall_rocker_device(device: dict[str, Any]) -> bool:
    """Return True for F2T55, FT55 and F4T55E wall rockers."""
    technical = _rocker_identity_text(device)
    if any(model in technical for model in ("F2T55", "F4T55E", "FT55", "F6-02-01-2CH", "F6-02-01-4CH")):
        return True
    # Legacy fallback only when EEDTOY technical identity is unavailable.
    legacy = _rocker_identity_text(device, include_name=True) if not technical else ""
    return any(model in legacy for model in ("F2T55", "F4T55E", "FT55"))


def _is_f4t55e_device(device: dict[str, Any]) -> bool:
    """Return True for the four-button F4T55E rocker device."""
    technical = _rocker_identity_text(device)
    if "F4T55E" in technical or "F6-02-01-4CH" in technical:
        return True
    return not technical and "F4T55E" in _rocker_identity_text(device, include_name=True)


def _rocker_button_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    return [
        EltakoYamlValueSensor(gateway, device, "button_label_de", "Gedrueckte Taste", None, None),
        EltakoYamlValueSensor(gateway, device, "button_position", "Tastenposition", None, None),
        EltakoYamlValueSensor(gateway, device, "signal_code", "Signalcode", None, None),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ]

def _is_fws61_device(device: dict[str, Any]) -> bool:
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    haystack = device_identity_text(device)
    return "FWS61" in haystack


def _weather_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    # A5-13-01 transmits separate telegram families:
    # - Identifier 0x01: dawn/twilight, temperature, wind, rain
    # - Identifier 0x02: sun/brightness west, south, east
    #
    # Do not create the legacy generic "Helligkeit" entity. For FWS61 it
    # duplicates the dawn value on identifier 0x01 and later gets overwritten
    # by the south value on identifier 0x02. Expose the clear ELTAKO values
    # instead: Daemmerung plus the three directional sun values.
    return [
        EltakoYamlValueSensor(gateway, device, "dawn_sensor", "Daemmerung", SensorDeviceClass.ILLUMINANCE, LUX_UNIT, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "sun_west", "Helligkeit West", SensorDeviceClass.ILLUMINANCE, LUX_UNIT, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "sun_south", "Helligkeit Sued", SensorDeviceClass.ILLUMINANCE, LUX_UNIT, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "sun_east", "Helligkeit Ost", SensorDeviceClass.ILLUMINANCE, LUX_UNIT, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "temperature", "Temperatur", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "wind_speed", "Windgeschwindigkeit", SensorDeviceClass.WIND_SPEED, KPH_UNIT, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ]



def _remove_obsolete_fts14em_rocker_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove legacy generic FTS14EM rocker helper sensors.

    FTS14EM has dedicated E1..En binary entities. Older builds also created
    four generic F6-02-01 helper sensors per input (button label, position,
    signal code and last telegram). They are redundant and must not remain in
    the Home Assistant entity registry after upgrading.
    """
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    suffixes = (
        "Gedrueckte Taste",
        "Gedrückte Taste",
        "Tastenposition",
        "Signalcode",
        "Letztes Telegramm",
    )
    obsolete_unique_ids: set[str] = set()
    for device in devices or []:
        if not isinstance(device, dict) or not _is_fts14em_device(device):
            continue
        if normalize_eep(device.get("eep")) != "F6-02-01":
            continue
        for suffix in suffixes:
            obsolete_unique_ids.add(_yaml_entity_unique_id(entry.entry_id, device, suffix))

    for unique_id in obsolete_unique_ids:
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        if not entity_id:
            continue
        try:
            registry.async_remove(entity_id)
            _LOGGER.info("Removed obsolete FTS14EM helper entity %s", entity_id)
        except Exception:
            _LOGGER.exception("Failed to remove obsolete FTS14EM helper entity %s", entity_id)


def _remove_obsolete_wall_rocker_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove old RPS debug helpers, but retain "Letztes Telegramm" in Diagnose."""
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    suffixes = (
        "Gedrueckte Taste",
        "Gedrückte Taste",
        "Tastenposition",
        "Signalcode",
    )
    suffix_tokens = {
        str(suffix).lower().replace(" ", "_").replace("/", "_")
        for suffix in suffixes
    }

    for device in devices or []:
        if not isinstance(device, dict) or not _is_wall_rocker_device(device):
            continue
        if normalize_eep(device.get("eep")) != "F6-02-01":
            continue

        known_unique_ids: set[str] = set()
        for base in {device_key(device), legacy_device_key(device)}:
            for suffix in suffixes:
                token = str(suffix).lower().replace(" ", "_").replace("/", "_")
                known_unique_ids.add(f"{DOMAIN}_{entry.entry_id}_{base}_{token}".lower())

        sender = str(device.get("id") or "").strip().lower()
        eep_token = normalize_eep(device.get("eep")).lower()

        for entity_entry in list(registry.entities.values()):
            if getattr(entity_entry, "config_entry_id", None) != entry.entry_id:
                continue
            if not str(getattr(entity_entry, "entity_id", "")).startswith("sensor."):
                continue
            if getattr(entity_entry, "platform", None) != DOMAIN:
                continue
            unique_id = str(getattr(entity_entry, "unique_id", "") or "").lower()
            suffix_match = any(unique_id.endswith("_" + token) for token in suffix_tokens)
            structural_match = bool(sender and sender in unique_id and eep_token in unique_id and suffix_match)
            if unique_id not in known_unique_ids and not structural_match:
                continue
            try:
                registry.async_remove(entity_entry.entity_id)
                _LOGGER.info("Removed obsolete wall-rocker helper entity %s", entity_entry.entity_id)
            except Exception:
                _LOGGER.exception("Failed to remove obsolete wall-rocker helper entity %s", entity_entry.entity_id)


def _migrate_a5_12_01_registry_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Reconcile legacy A5-12-01 meter entities with the current unique IDs."""
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    suffixes = ("Zaehlerstand", "Aktuelle Leistung", "Letztes Telegramm")
    for device in devices or []:
        if not isinstance(device, dict):
            continue
        if normalize_platform(device.get("platform")) != "sensor":
            continue
        if normalize_eep(device.get("eep")) != "A5-12-01":
            continue

        sender = str(device.get("id") or "").strip().lower()
        if not sender:
            continue
        eep_token = "a5-12-01"

        for suffix in suffixes:
            suffix_token = suffix.lower().replace(" ", "_").replace("/", "_")
            desired_unique_id = _yaml_entity_unique_id(entry.entry_id, device, suffix)
            desired_entity_id = registry.async_get_entity_id("sensor", DOMAIN, desired_unique_id)

            candidates = []
            for entity_entry in list(registry.entities.values()):
                if getattr(entity_entry, "config_entry_id", None) != entry.entry_id:
                    continue
                if getattr(entity_entry, "platform", None) != DOMAIN:
                    continue
                if not str(getattr(entity_entry, "entity_id", "")).startswith("sensor."):
                    continue
                unique_id = str(getattr(entity_entry, "unique_id", "") or "").lower()
                if sender not in unique_id or eep_token not in unique_id:
                    continue
                if not unique_id.endswith("_" + suffix_token):
                    continue
                candidates.append(entity_entry)

            if desired_entity_id is None and candidates:
                keep = candidates.pop(0)
                try:
                    registry.async_update_entity(keep.entity_id, new_unique_id=desired_unique_id)
                    desired_entity_id = keep.entity_id
                    _LOGGER.info("Migrated A5-12-01 meter entity %s to current unique_id", keep.entity_id)
                except Exception:
                    _LOGGER.exception("Failed to migrate A5-12-01 meter entity %s", keep.entity_id)

            for candidate in candidates:
                if candidate.entity_id == desired_entity_id:
                    continue
                try:
                    registry.async_remove(candidate.entity_id)
                    _LOGGER.info("Removed duplicate A5-12-01 meter entity %s", candidate.entity_id)
                except Exception:
                    _LOGGER.exception("Failed to remove duplicate A5-12-01 meter entity %s", candidate.entity_id)


def _remove_owned_legacy_sensor_entities(registry, entry, unique_ids: set[str], label: str) -> None:
    """Remove only our own obsolete sensors from this config entry.

    Never scan and remove arbitrary registry entries by unique_id alone:
    another integration may use the same ID. The platform lookup plus the
    config_entry_id guard also protects other ELTAKO gateway entries.
    """
    for unique_id in sorted(unique_ids):
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        if entity_id is None:
            continue
        entity_entry = registry.async_get(entity_id)
        if (
            entity_entry is None
            or entity_entry.platform != DOMAIN
            or entity_entry.config_entry_id != entry.entry_id
        ):
            continue
        try:
            registry.async_remove(entity_id)
            _LOGGER.info("Removed obsolete %s entity %s", label, entity_id)
        except Exception:
            _LOGGER.exception("Failed to remove obsolete %s entity %s", label, entity_id)


def _remove_obsolete_gateway_path_entities(hass, entry) -> None:
    """Remove legacy gateway path sensors from the entity registry.

    v0.1.125/0.1.126 exposed the raw serial path and the normalized stable
    serial path as two separate diagnostic sensors. They are too long for the
    device page and duplicate internal resolver details. The resolver still
    uses stable /dev/serial/by-id paths internally.
    """
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    obsolete_unique_ids = {
        f"{DOMAIN}_{entry.entry_id}_gateway_serial_path".lower(),
        f"{DOMAIN}_{entry.entry_id}_gateway_stable_serial_path".lower(),
    }

    _remove_owned_legacy_sensor_entities(registry, entry, obsolete_unique_ids, "gateway path")

def _remove_obsolete_d5_battery_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove battery voltage entities from D5 contact devices without battery."""
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    obsolete_unique_ids: set[str] = set()
    for device in devices or []:
        if not isinstance(device, dict):
            continue
        eep = normalize_eep(device.get("eep"))
        # Remove old FTKE battery entities even after EEDTOY has been corrected
        # from D5-00-01 to F6-10-00.  FTKE does not send battery voltage.
        if eep not in ("D5-00-01", "F6-10-00"):
            continue
        if eep == "D5-00-01":
            # FTK is a shared historical profile. Missing subtype evidence
            # is not sufficient justification to delete a registry entry.
            if _d5_00_01_has_battery_voltage(device):
                continue
            if "FTKE" not in technical_device_type(device):
                continue
        obsolete_unique_ids.add(f"{DOMAIN}_{entry.entry_id}_{device_key(device)}_batteriespannung")
        # The previous wrong FTKE export used the same device address/name but
        # D5-00-01 in the unique_id.  Add that legacy key explicitly.
        if eep == "F6-10-00":
            legacy = dict(device)
            legacy["eep"] = "D5-00-01"
            obsolete_unique_ids.add(f"{DOMAIN}_{entry.entry_id}_{device_key(legacy)}_batteriespannung")

    _remove_owned_legacy_sensor_entities(registry, entry, obsolete_unique_ids, "D5-00-01 battery voltage")


def _remove_obsolete_weather_brightness_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove the legacy A5-13-01 generic brightness entity from registry.

    Older builds created a duplicate entity named "Helligkeit" for A5-13-01.
    It represented dawn in one telegram and south brightness in another, so it
    was ambiguous. Remove exactly this obsolete unique_id while keeping
    Helligkeit Ost/Sued/West.
    """
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    obsolete_unique_ids: set[str] = set()
    for device in devices or []:
        if not isinstance(device, dict):
            continue
        if normalize_eep(device.get("eep")) != "A5-13-01":
            continue
        if normalize_platform(device.get("platform")) != "sensor":
            continue
        obsolete_unique_ids.add(f"{DOMAIN}_{entry.entry_id}_{device_key(device)}_helligkeit")

    if not obsolete_unique_ids:
        return

    _remove_owned_legacy_sensor_entities(registry, entry, obsolete_unique_ids, "A5-13-01 generic brightness")


def _remove_obsolete_ftr_hvac_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove only old synthetic FTR HVAC sensors owned by this entry.

    No other A5-10-06 or Series-14 entities are modified. Preserve real
    FTR temperatures, last seen, and FTR65HS night reduction sensors.
    """
    unique_ids = {
        _yaml_entity_unique_id(entry.entry_id, device, "Betriebsart")
        for device in devices or []
        if is_ftr_temperature_device(device)
    }
    if unique_ids:
        _remove_owned_legacy_sensor_entities(
            er.async_get(hass), entry, unique_ids, "synthetic FTR HVAC mode"
        )


def _remove_obsolete_fbh_temperature_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove legacy temperature only from non-temperature FBH devices.

    FBH55ESB leaves DB1 unused, while FBHT55ESB deliberately carries
    temperature in DB1. The previous cleanup treated both product variants as
    identical and therefore removed the valid FBHT temperature entity.
    """
    registry = er.async_get(hass)
    for device in devices or []:
        if not isinstance(device, dict) or normalize_eep(device.get("eep")) != "A5-08-01":
            continue
        if _is_fbht_device(device):
            continue
        unique_id = _yaml_entity_unique_id(entry.entry_id, device, "Temperatur")
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        if not entity_id:
            continue
        try:
            registry.async_remove(entity_id)
            _LOGGER.info("Removed obsolete FBH A5-08-01 temperature entity %s", entity_id)
        except Exception:
            _LOGGER.exception("Failed to remove obsolete FBH temperature entity %s", entity_id)



def _remove_obsolete_a5_04_03_generic_entities(hass, entry, devices: list[dict[str, Any]]) -> None:
    """Remove the legacy raw-value FTFSB entity created before A5-04-03 support.

    Temperature, humidity and last-seen entities use stable suffixed unique IDs.
    The old unsuffixed generic entity only exposed the four raw data bytes and
    would otherwise remain as an unavailable duplicate after the upgrade.
    """
    try:
        registry = er.async_get(hass)
    except Exception:
        return

    obsolete_unique_ids = {
        f"{DOMAIN}_{entry.entry_id}_{device_key(device)}"
        for device in devices or []
        if isinstance(device, dict)
        and normalize_platform(device.get("platform")) == "sensor"
        and normalize_eep(device.get("eep")) == "A5-04-03"
    }
    _remove_owned_legacy_sensor_entities(registry, entry, obsolete_unique_ids, "A5-04-03 raw-value")


def _meter_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    return [
        EltakoYamlValueSensor(gateway, device, "energy_total", "Zaehlerstand", SensorDeviceClass.ENERGY, KWH_UNIT, state_class="total_increasing"),
        EltakoYamlValueSensor(gateway, device, "current_power", "Aktuelle Leistung", SensorDeviceClass.POWER, WATT_UNIT, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ]


def _a5_08_01_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    voltage_sensor = EltakoYamlValueSensor(
        gateway,
        device,
        "voltage",
        "Spannung",
        SensorDeviceClass.VOLTAGE,
        UnitOfElectricPotential.VOLT,
        state_class="measurement",
    )
    if _is_f4usm61b_device(device) and _f4usm61b_mode(device) in {3, 6}:
        # F4USM61B modes 3/6 carry the battery/supply voltage in the normal
        # A5-08-01 data telegram. Keep the existing unique ID (..._spannung)
        # so current HA entities/history are preserved, but let Home Assistant
        # translate the visible label.
        voltage_sensor._attr_translation_key = "battery_voltage"
        if hasattr(voltage_sensor, "_attr_name"):
            del voltage_sensor._attr_name

    entities: list[SensorEntity] = [
        EltakoYamlValueSensor(gateway, device, "brightness", "Helligkeit", SensorDeviceClass.ILLUMINANCE, LUX_UNIT, state_class="measurement"),
        voltage_sensor,
    ]
    if _is_fbht_device(device):
        entities.append(
            EltakoYamlValueSensor(
                gateway,
                device,
                "temperature",
                "Temperatur",
                SensorDeviceClass.TEMPERATURE,
                UnitOfTemperature.CELSIUS,
                state_class="measurement",
            )
        )
    entities.append(EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None))
    return entities


def _a5_07_01_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    if _is_f4usm61b_device(device) and _f4usm61b_mode(device) == 8:
        return [
            EltakoF4USM61BMode8ValueSensor(gateway, device, "movement_detection_mode", "Bewegungserkennung", None, None),
            EltakoF4USM61BMode8ValueSensor(
                gateway,
                device,
                "battery_voltage",
                "Batteriespannung",
                SensorDeviceClass.VOLTAGE,
                UnitOfElectricPotential.VOLT,
                state_class="measurement",
            ),
            EltakoF4USM61BMode8ValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
        ]
    return [
        EltakoYamlValueSensor(gateway, device, "movement_detection_mode", "Bewegungserkennung", None, None),
        EltakoYamlValueSensor(gateway, device, "battery_voltage", "Batteriespannung", SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ]


def _a5_10_06_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    """Room controller / temperature sensor values.

    FTR temperature transmitters do not report a general HVAC operating
    mode. Keep their temperature and target sensors, but never create a
    synthetic 'Betriebsart' entity. Non-FTR profiles are untouched.
    """
    entities = [
        EltakoYamlValueSensor(gateway, device, "temperature", "Temperatur", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
        EltakoYamlValueSensor(gateway, device, "target_temperature", "Solltemperatur", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
    ]
    if not is_ftr_temperature_device(device):
        entities.append(
            EltakoYamlValueSensor(gateway, device, "hvac_mode", "Betriebsart", None, None)
        )
    if ftr_has_night_setback(device):
        entities.append(
            EltakoYamlValueSensor(gateway, device, "night_setback_k", "Nachtabsenkung", None, "K")
        )
    entities.append(
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None)
    )
    return entities



def _a5_04_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    entities: list[SensorEntity] = [
        EltakoYamlValueSensor(gateway, device, "temperature", "Temperatur", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
        EltakoYamlValueSensor(gateway, device, "humidity", "Luftfeuchtigkeit", SensorDeviceClass.HUMIDITY, PERCENTAGE),
    ]
    if not _is_flgtf_device(device):
        entities.append(EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None))
    return entities


def _a5_09_0c_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    entities: list[SensorEntity] = [
        EltakoYamlValueSensor(gateway, device, "tvoc", "TVOC", VOC_DEVICE_CLASS, CONCENTRATION_PARTS_PER_BILLION, state_class="measurement"),
    ]
    if not _is_flgtf_device(device):
        entities.append(EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None))
    return entities


def _a5_09_04_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    return [
        EltakoYamlValueSensor(gateway, device, "carbon_dioxide", "CO2", CO2_DEVICE_CLASS, CONCENTRATION_PARTS_PER_MILLION, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "temperature", "Temperatur", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "humidity", "Luftfeuchtigkeit", SensorDeviceClass.HUMIDITY, PERCENTAGE, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ]


def _futh55ed_fks_kp_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    return [
        EltakoYamlValueSensor(gateway, device, "target_temperature_command", "Solltemperaturvorgabe", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
        EltakoYamlValueSensor(gateway, device, "valve_position_command", "Ventilvorgabe", None, PERCENTAGE, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "room_temperature_command", "Raumtemperaturvorgabe", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ]


def _futh55ed_fks_hora_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    return [
        EltakoYamlValueSensor(gateway, device, "valve_position_command", "Ventilvorgabe", None, PERCENTAGE, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "target_temperature_command", "Solltemperaturvorgabe", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
        EltakoYamlValueSensor(gateway, device, "control_raw", "Steuerdaten Rohwert", None, None),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ]


def _futh55ed_hygrostat_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    return [
        EltakoYamlValueSensor(gateway, device, "temperature", "Temperatur", SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS),
        EltakoYamlValueSensor(gateway, device, "humidity", "Luftfeuchtigkeit", SensorDeviceClass.HUMIDITY, PERCENTAGE, state_class="measurement"),
    ]


def _a5_20_01_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    # A real FKS-SV already exposes its chosen Isttemperatur on the climate
    # entity. A second temperature sensor could display a different smoothed
    # valve reading, even when an external source is selected.
    entities: list[SensorEntity] = []
    if not is_fks_sv_device(device):
        entities.append(
            EltakoYamlValueSensor(
                gateway, device, "temperature", "Temperatur",
                SensorDeviceClass.TEMPERATURE, UnitOfTemperature.CELSIUS,
            )
        )
    entities.extend([
        EltakoYamlValueSensor(gateway, device, "valve_position", "Ventilstellung", None, PERCENTAGE, state_class="measurement"),
        EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None),
    ])
    return entities

def _ffg7b_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    """Create the three-state FFG7B window sensor and diagnostics."""
    eep = normalize_eep(device.get("eep"))
    entities: list[SensorEntity] = [
        EltakoYamlEnumSensor(
            gateway,
            device,
            "window_state",
            "Fensterzustand",
            ("geschlossen", "gekippt", "offen"),
        ),
    ]
    if eep == "A5-14-09":
        entities.append(
            EltakoYamlValueSensor(
                gateway,
                device,
                "battery_voltage",
                "Batteriespannung",
                SensorDeviceClass.VOLTAGE,
                UnitOfElectricPotential.VOLT,
                state_class="measurement",
            )
        )
    entities.append(EltakoYamlValueSensor(gateway, device, "last_seen", "Letztes Telegramm", None, None))
    return entities


def _d5_00_01_has_battery_voltage(device: dict[str, Any]) -> bool:
    return has_ftkb_battery_profile(device)


def _d5_00_01_entities(gateway, device: dict[str, Any]) -> list[SensorEntity]:
    if _is_f4usm61b_device(device) and _f4usm61b_mode(device) in {4, 7}:
        last_seen_sensor: SensorEntity = EltakoF4USM61BLastSeenSensor(gateway, device)
    else:
        last_seen_sensor = EltakoYamlValueSensor(
            gateway,
            device,
            "last_seen",
            "Letztes Telegramm",
            None,
            None,
        )

    entities: list[SensorEntity] = [last_seen_sensor]
    if _d5_00_01_has_battery_voltage(device):
        entities.insert(
            0,
            EltakoYamlValueSensor(gateway, device, "battery_voltage", "Batteriespannung", SensorDeviceClass.VOLTAGE, UnitOfElectricPotential.VOLT),
        )
    return entities

def _configured_meter_tariffs(device: dict[str, Any]) -> set[int]:
    tariffs = device.get("meter_tariffs")
    if not tariffs:
        raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
        tariffs = raw.get("meter_tariffs") if isinstance(raw, dict) else None
    if not tariffs:
        return set()
    if not isinstance(tariffs, (list, tuple, set)):
        tariffs = [tariffs]
    result: set[int] = set()
    for tariff in tariffs:
        try:
            result.add(int(tariff))
        except (TypeError, ValueError):
            continue
    return result


A5_12_01_DB0_TYPED_METER_MODELS = {
    "FWZ14",
    "FWZ12",
    "F3Z14D",
    "DSZ14",
}


def _is_db0_typed_a5_12_01_meter(device: dict[str, Any]) -> bool:
    """Return true for ELTAKO A5-12-01 meters where DB0 is a telegram type.

    These devices use DB3..DB1 as 24-bit value and DB0 as fixed telegram type:
    0x09/0x19 = energy in 0.1 kWh, 0x0C/0x1C = momentary power in W.
    The tariff/channel information is already encoded by DB0, so the normal
    generic A5-12-01 bit-field filter must not block these telegrams.
    """
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    haystack = device_identity_text(device)
    return any(model in haystack for model in A5_12_01_DB0_TYPED_METER_MODELS)


# Backwards-compatible name used by older logic in this file.
def _is_f3z14d_device(device: dict[str, Any]) -> bool:
    return _is_db0_typed_a5_12_01_meter(device)



def _db0_typed_meter_telegram_type(decoded: dict[str, Any]) -> int | None:
    """Return A5-12-01 DB0 telegram type from decoded data_hex if available."""
    data_hex = decoded.get("data_hex") or decoded.get("value")
    if not data_hex:
        return None
    try:
        parts = str(data_hex).replace(":", "-").split("-")
        if len(parts) < 4:
            return None
        return int(parts[3], 16)
    except (TypeError, ValueError):
        return None


def _decode_db0_typed_a5_12_01_meter(device: dict[str, Any], decoded: dict[str, Any]) -> dict[str, Any]:
    """Decode ELTAKO-specific A5-12-01 DB0 telegram types.

    DB3..DB1 is a 24-bit value. DB0 selects the semantic value:
    0x09/0x19 = energy in 0.1 kWh, 0x0C/0x1C = momentary power in W.
    """
    if not _is_db0_typed_a5_12_01_meter(device):
        return {}

    db0 = _db0_typed_meter_telegram_type(decoded)
    if db0 is None:
        return {}

    try:
        raw_value = int(decoded.get("meter_raw_counter"))
    except (TypeError, ValueError):
        data_hex = decoded.get("data_hex") or decoded.get("value")
        try:
            db3, db2, db1, _ = [int(part, 16) for part in str(data_hex).replace(":", "-").split("-")[:4]]
            raw_value = (db3 << 16) | (db2 << 8) | db1
        except Exception:
            return {}

    if db0 == 0x09:
        return {
            "is_meter_reading": True,
            "energy_total": round(raw_value / 10.0, 1),
            "counter": raw_value,
            "tariff": "normal",
            "telegram_type": "energy_normal",
            "telegram_type_code": "0x09",
        }
    if db0 == 0x0C:
        return {
            "is_power_reading": True,
            "current_power": raw_value,
            "tariff": "normal",
            "telegram_type": "power_normal",
            "telegram_type_code": "0x0C",
        }
    if db0 == 0x19:
        return {
            "is_meter_reading": True,
            "energy_total": round(raw_value / 10.0, 1),
            "counter": raw_value,
            "tariff": "night",
            "telegram_type": "energy_night",
            "telegram_type_code": "0x19",
        }
    if db0 == 0x1C:
        return {
            "is_power_reading": True,
            "current_power": raw_value,
            "tariff": "night",
            "telegram_type": "power_night",
            "telegram_type_code": "0x1C",
        }
    return {"telegram_type": f"unknown_0x{db0:02X}", "telegram_type_code": f"0x{db0:02X}"}

def _meter_telegram_matches_config(device: dict[str, Any], decoded: dict[str, Any]) -> bool:
    # ELTAKO DB0-typed A5-12-01 meters encode tariff/value type directly in DB0.
    # For these devices meter_tariffs is a UI/YAML hint and must not reject valid
    # energy or power telegrams. Matching by physical sender/address happened in gateway.py.
    if _is_db0_typed_a5_12_01_meter(device):
        return True

    configured = _configured_meter_tariffs(device)
    if not configured:
        return True
    channel = decoded.get("measurement_channel")
    try:
        channel_int = int(channel)
    except (TypeError, ValueError):
        return False

    # Some Series-14 A5-12-01 meters report the default tariff/channel as 0
    # even when the older generated YAML contains meter_tariffs: [1]. Treat 0
    # as the default tariff for single-tariff meter devices.
    if channel_int == 0 and configured == {1}:
        return True

    return channel_int in configured


class EltakoYamlGenericSensor(EltakoYamlEntity, SensorEntity):
    def __init__(self, gateway, device: dict[str, Any]) -> None:
        super().__init__(gateway, device)
        self._value = None
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    async def async_added_to_hass(self) -> None:
        """Restore the last generic value without temperature-only attributes."""
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in {"unknown", "unavailable", ""}:
            return
        value: Any = last_state.state
        try:
            if getattr(self, "_attr_native_unit_of_measurement", None) is not None:
                value = float(value)
        except (TypeError, ValueError):
            pass
        self._value = value

    @property
    def native_value(self):
        return self._value

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return
        # Preserve valid falsy measurements (e.g. 0 or False).
        value = telegram.decoded.get("value")
        if value is None:
            value = telegram.decoded.get("raw")
        self._value = value
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()



def _format_timestamp_seconds(value: Any) -> Any:
    """Return a clean local-time timestamp string without microseconds.

    Telegram timestamps are produced internally as timezone-aware UTC values.
    Home Assistant displays entity history in the user's local timezone. Convert
    the displayed diagnostic value to local time as well so the left value and
    the activity timestamp do not differ by the UTC offset.
    """
    if value in (None, ""):
        return value
    try:
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))

        if parsed.tzinfo is not None and dt_util is not None:
            parsed = dt_util.as_local(parsed)

        return parsed.replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        text = str(value)
        # Fast fallback for malformed ISO-like strings.
        if "T" in text:
            text = text.split("+", 1)[0].split("Z", 1)[0]
            if "." in text:
                text = text.split(".", 1)[0]
            return text.replace("T", " ")
        return value

def _decode_fco2tf65_from_telegram(telegram) -> dict[str, Any] | None:
    """Return a verified A5-09-04 payload from the original four data bytes."""
    decoded = getattr(telegram, "decoded", None)
    if not isinstance(decoded, dict):
        return None

    data: bytes | None = None
    data_hex = decoded.get("data_hex") or decoded.get("value")
    if isinstance(data_hex, str):
        try:
            candidate = bytes.fromhex(data_hex.replace("-", " ").replace(":", " "))
            if len(candidate) == 4:
                data = candidate
        except ValueError:
            data = None

    if data is None:
        raw = decoded.get("raw")
        if isinstance(raw, (list, tuple)) and len(raw) >= 4:
            try:
                data = bytes(int(value) & 0xFF for value in raw[:4])
            except (TypeError, ValueError):
                data = None

    if data is None:
        return None

    try:
        return decode_a5_09_04(data)
    except (TypeError, ValueError):
        return None


class EltakoFlgtfLastSeenSensor(EltakoYamlEntity, SensorEntity):
    """One combined last-seen timestamp for both FLGTF telegram profiles."""

    def __init__(self, gateway, devices: list[dict[str, Any]]) -> None:
        if not devices:
            raise ValueError("FLGTF last-seen sensor requires at least one device")
        primary = next(
            (device for device in devices if normalize_eep(device.get("eep")) == "A5-09-0C"),
            devices[0],
        )
        super().__init__(gateway, primary, name="Letztes Telegramm")
        self._attr_name = display_label(gateway, "Letztes Telegramm")
        base_id = _flgtf_device_base_id(primary) or str(primary.get("id") or "FLGTF").upper()
        safe_base_id = str(base_id).lower().replace("-", "_").replace(" ", "_")
        self._attr_unique_id = f"{DOMAIN}_{gateway.entry_id}_flgtf_{safe_base_id}_last_seen"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC
        self._sender_ids = {
            str(device.get("id") or "").upper()
            for device in devices
            if str(device.get("id") or "").strip()
        }
        self._value = None
        self._remove_listener = gateway.register_listener(self._handle_telegram)
        self._attr_extra_state_attributes["enocean_ids"] = sorted(self._sender_ids)
        self._attr_extra_state_attributes["profiles"] = sorted(
            {normalize_eep(device.get("eep")) for device in devices if device.get("eep")}
        )

    @property
    def native_value(self):
        return self._value

    def _handle_telegram(self, telegram) -> None:
        if str(getattr(telegram, "sender_id", "")).upper() not in self._sender_ids:
            return
        self._value = _format_timestamp_seconds(datetime.now().astimezone())
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()


def _remove_obsolete_flgtf_last_seen_entities(hass, entry, devices) -> None:
    """Remove the two former per-profile FLGTF last-seen entities.

    v0.1.145 and earlier created one timestamp for A5-09-0C and another for
    A5-04-02. Both are attached to the same physical FLGTF device, so Home
    Assistant displayed two identical rows. The new shared entity has a new
    stable unique ID and listens to both EnOcean addresses.
    """
    registry = er.async_get(hass)
    obsolete_unique_ids: set[str] = set()
    for device in devices or []:
        if not isinstance(device, dict) or not _is_flgtf_device(device):
            continue
        obsolete_unique_ids.add(_yaml_entity_unique_id(entry.entry_id, device, "Letztes Telegramm"))

    for unique_id in obsolete_unique_ids:
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, unique_id)
        if not entity_id:
            continue
        try:
            registry.async_remove(entity_id)
            _LOGGER.info("Removed obsolete per-profile FLGTF last-seen entity %s", entity_id)
        except Exception:
            _LOGGER.exception("Failed to remove obsolete FLGTF last-seen entity %s", entity_id)


class EltakoYamlEnumSensor(EltakoYamlEntity, SensorEntity):
    """Text sensor with a fixed set of valid states."""

    def __init__(
        self,
        gateway,
        device: dict[str, Any],
        key: str,
        suffix: str,
        options: tuple[str, ...],
    ) -> None:
        super().__init__(gateway, device, suffix=suffix)
        self.key = key
        if key == "window_state":
            self._attr_translation_key = "window_state"
            if hasattr(self, "_attr_name"):
                del self._attr_name
        self._value = None
        self._attr_device_class = getattr(SensorDeviceClass, "ENUM", None)
        self._attr_options = list(options)
        self._attr_icon = "mdi:window-open-variant"
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is None or last_state.state in {"unknown", "unavailable", ""}:
            return
        value: Any = last_state.state
        try:
            if getattr(self, "_attr_native_unit_of_measurement", None) is not None:
                value = float(value)
        except (TypeError, ValueError):
            pass
        self._value = value

    @property
    def native_value(self):
        return self._value

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return
        if _is_ffg7b_device(self.device_config):
            enrich_ffg7b_decoded(telegram.decoded)
        value = telegram.decoded.get(self.key)
        if value not in self._attr_options:
            return
        self._value = value
        self._attr_extra_state_attributes["tilted"] = bool(telegram.decoded.get("tilted"))
        self._attr_extra_state_attributes["open"] = bool(telegram.decoded.get("open"))
        for attr_key in (
            "data_hex",
            "configured_eep",
            "detected_eep",
            "data_layout",
            "window_state_raw",
            "window_state_normalized",
            "window_state_byte_index",
            "window_state_encoding",
        ):
            if attr_key in telegram.decoded:
                self._attr_extra_state_attributes[attr_key] = telegram.decoded[attr_key]
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()


class EltakoF4USM61BBatterySensor(EltakoYamlEntity, SensorEntity):
    """Battery voltage received from the F4USM61B physical sender ID."""

    def __init__(self, gateway, device: dict[str, Any], physical_unique_id: str) -> None:
        battery_device = dict(device)
        battery_device["id"] = physical_unique_id
        battery_device["eep"] = "A5-07-01"
        battery_device["platform"] = "sensor"
        battery_device["name"] = str(device.get("name") or "F4USM61B").split(" Kanal ")[0]
        super().__init__(gateway, battery_device, suffix="Batteriespannung")
        self._attr_translation_key = "battery_voltage"
        if hasattr(self, "_attr_name"):
            del self._attr_name
        self._physical_unique_id = physical_unique_id.upper()
        self._value = None
        self._attr_device_class = SensorDeviceClass.VOLTAGE
        self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
        if SensorStateClass is not None:
            self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_extra_state_attributes["battery_sender_id"] = self._physical_unique_id
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def native_value(self):
        return self._value

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != self._physical_unique_id:
            return

        # Always expose reception diagnostics, including the jumper/E2 learn
        # telegram.  The learn telegram confirms the physical sender ID but is
        # not a battery measurement and therefore must not be converted into a
        # voltage value.
        self._attr_extra_state_attributes["battery_sender_id"] = self._physical_unique_id
        self._attr_extra_state_attributes["learn_telegram"] = bool(
            telegram.decoded.get("learn_telegram")
        )
        for key in (
            "battery_raw",
            "data_hex",
            "telegram_type",
            "last_seen",
            "configured_eep",
            "detected_eep",
        ):
            if key in telegram.decoded:
                self._attr_extra_state_attributes[key] = telegram.decoded[key]

        value = telegram.decoded.get("battery_voltage", telegram.decoded.get("voltage"))
        if value is not None and not telegram.decoded.get("learn_telegram"):
            self._value = value
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()



class EltakoFAE14LPRModeSensor(EltakoYamlEntity, SensorEntity):
    """Bidirectional operating-mode feedback for one FAE14LPR channel."""

    _attr_icon = "mdi:radiator"

    def __init__(self, gateway, device: dict[str, Any]) -> None:
        super().__init__(gateway, device, suffix="Betriebsart")
        self._attr_translation_key = "fae_operating_mode"
        self._value = None
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    @property
    def native_value(self):
        return self._value

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return
        mode = telegram.decoded.get("heating_mode")
        if mode is None:
            return
        self._value = telegram.decoded.get("heating_mode_label", mode)
        for key in (
            "heating_mode",
            "button_action",
            "signal_code",
            "temperature_reduction",
            "frost_protection",
            "last_seen",
        ):
            if key in telegram.decoded:
                self._attr_extra_state_attributes[key] = telegram.decoded[key]
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()

class EltakoYamlValueSensor(EltakoYamlEntity, SensorEntity):
    def _apply_temperature_smoothing(self, value: Any) -> Any:
        """Apply a light EMA only to measured temperature sensors."""
        if not self._smooth_temperature:
            return value
        try:
            raw = float(value)
        except (TypeError, ValueError):
            return value
        self._attr_extra_state_attributes["raw_temperature"] = raw
        self._attr_extra_state_attributes["temperature_filter"] = "EMA alpha=0.25"
        if self._temperature_ema_value is None:
            filtered = raw
        else:
            filtered = (
                self._temperature_ema_alpha * raw
                + (1.0 - self._temperature_ema_alpha) * self._temperature_ema_value
            )
        self._temperature_ema_value = filtered
        return round(filtered, 2)

    def __init__(
        self,
        gateway,
        device: dict[str, Any],
        key: str,
        suffix: str,
        device_class: SensorDeviceClass | None,
        unit: str | None,
        state_class: str | None = None,
    ) -> None:
        super().__init__(gateway, device, suffix=suffix)
        self.key = key
        translation_key = _SENSOR_TRANSLATION_KEYS.get(key)
        if translation_key:
            # Keep the established unique_id/entity_id. Only the visible entity
            # name is delegated to Home Assistant's translation system.
            self._attr_translation_key = translation_key
            # EltakoBaseEntity creates _attr_name. Home Assistant only consults
            # translation_key when _attr_name is absent, not when it is None.
            if hasattr(self, "_attr_name"):
                del self._attr_name
        # Keep robust functional names for FUTH controller sensors even when
        # HA temporarily lacks custom-integration translations.  Leave all
        # existing unique IDs/entity IDs untouched.
        raw_device = device.get("raw") if isinstance(device.get("raw"), dict) else {}
        model_text = device_identity_text(device)
        if any(model in model_text for model in ("FUTH55", "FUTH65D")) and normalize_eep(device.get("eep")) in {"A5-10-06", "A5-10-12"}:
            futh_label = {
                "temperature": "Isttemperatur",
                "target_temperature": "Solltemperatur",
                "hvac_mode": "Betriebsart",
                "night_setback_k": "Nachtabsenkung",
                "last_seen": "Letztes Telegramm",
                "humidity": "Luftfeuchtigkeit",
            }.get(key)
            if futh_label:
                self._attr_name = display_label(gateway, futh_label)
                # The explicit localized fallback is more reliable than an
                # unresolved translation key on custom integration reload.
                self._attr_translation_key = translation_key if key == "hvac_mode" else None
        self._value = None
        self._last_valid_numeric_value = None
        self._last_energy_sample_for_power = None
        self._last_energy_sample_ts = None
        self._temperature_ema_alpha = 0.25
        self._temperature_ema_value = None
        self._futh_temperature = (
            futh_temperature_channel(gateway, device)
            if key == "temperature" and device.get("futh_temperature_sender_id") else None
        )
        self._remove_futh_temperature_listener = None
        self._smooth_temperature = (device_class == SensorDeviceClass.TEMPERATURE and key == "temperature"
                                    and self._futh_temperature is None)
        self._attr_device_class = device_class
        if self._futh_temperature is not None:
            self._attr_suggested_display_precision = 1
        self._attr_native_unit_of_measurement = unit
        if (key == "humidity" and normalize_eep(device.get("eep")) == "A5-10-12"
                and is_futh(device)):
            self._attr_suggested_display_precision = 0

        if key == "frw_status":
            self._attr_device_class = getattr(SensorDeviceClass, "ENUM", None)
            self._attr_options = ["Frei", "Rauchalarm"]
            self._attr_icon = "mdi:smoke-detector"

        if key in {"button_label_de", "button_position"}:
            self._attr_device_class = getattr(SensorDeviceClass, "ENUM", None)
            self._attr_options = [
                "left_top",
                "right_top",
                "left_bottom",
                "right_bottom",
                "released",
            ]

        # "Letztes Telegramm" is diagnostic metadata, not a measurement.
        # Keep the existing sensor entity and unique ID, but let Home Assistant
        # display every YAML last-seen entity in the device's Diagnose section.
        if key == "last_seen":
            self._attr_entity_category = EntityCategory.DIAGNOSTIC

        # Home Assistant can convert temperature sensors to the configured
        # unit system for display, for example to Fahrenheit. ELTAKO telegrams
        # and the integration semantics are Celsius-based, therefore we set a
        # suggested unit for every temperature value so entities stay displayed
        # as °C even on installations whose global unit system prefers °F.
        if device_class == SensorDeviceClass.TEMPERATURE or key in {"temperature", "target_temperature"}:
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_suggested_unit_of_measurement = UnitOfTemperature.CELSIUS
        elif device_class == SensorDeviceClass.WIND_SPEED or key == "wind_speed":
            self._attr_native_unit_of_measurement = KPH_UNIT
            self._attr_suggested_unit_of_measurement = KPH_UNIT

        if state_class and SensorStateClass is not None:
            try:
                self._attr_state_class = getattr(SensorStateClass, state_class.upper())
            except Exception:
                self._attr_state_class = state_class
        elif state_class:
            self._attr_state_class = state_class
        self._remove_listener = gateway.register_listener(self._handle_telegram)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        channel = getattr(self, "_futh_temperature", None)
        if channel is not None:
            # Only the canonical hygrostat sensor may restore this value.
            if normalize_eep(self.device_config.get("eep")) == "A5-10-12" and last_state is not None:
                channel.restore(last_state.state)
            self._value = channel.value
            self._remove_futh_temperature_listener = channel.subscribe(self._on_futh_temperature)
            return
        if last_state is None or last_state.state in {"unknown", "unavailable", ""}:
            return
        value: Any = last_state.state
        try:
            if getattr(self, "_attr_native_unit_of_measurement", None) is not None:
                value = float(value)
        except (TypeError, ValueError):
            pass
        # After migrating the former generic A5-06-01 raw sensor, its
        # restored state can still contain a telegram such as 63-00-00-09.
        # Never publish that string as a numeric illuminance measurement.
        if self.key == "brightness" and is_eltako_illuminance_device(self.device_config):
            try:
                value = float(value)
            except (TypeError, ValueError):
                return
        if self.key in {"button_label_de", "button_position"}:
            value = _normalize_rocker_position(value)
        if (self.key == "humidity" and normalize_eep(self.device_config.get("eep")) == "A5-10-12"
                and is_futh(self.device_config)):
            try:
                value = int(float(value) + 0.5)
            except (TypeError, ValueError):
                return
        self._value = value
        if normalize_eep(self.device_config.get("eep")) == "A5-12-01" and self.key in {"energy_total", "counter"}:
            try:
                self._last_valid_numeric_value = float(value)
            except (TypeError, ValueError):
                self._last_valid_numeric_value = None

    @property
    def native_value(self):
        return self._value

    def _on_futh_temperature(self, value) -> None:
        self._value = value
        if self._futh_temperature.raw_temperature is not None:
            self._attr_extra_state_attributes["raw_temperature"] = self._futh_temperature.raw_temperature
            self._attr_extra_state_attributes["temperature_filter"] = "EMA alpha=0.25"
        self.schedule_update_ha_state()

    def _handle_telegram(self, telegram) -> None:
        channel = getattr(self, "_futh_temperature", None)
        if channel is not None:
            # Legacy A5-10-06 temperature aliases, if still registered,
            # mirror the same A5-10-12 sensor instead of a second value.
            channel.update(telegram)
            return
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return

        if self.key == "last_seen":
            self._value = _format_timestamp_seconds(datetime.now().astimezone())
            self.schedule_update_ha_state()
            return

        configured_eep = normalize_eep(self.device_config.get("eep"))

        if _is_ffg7b_device(self.device_config):
            enrich_ffg7b_decoded(telegram.decoded)

        if configured_eep in {"A5-04-01", "A5-04-02", "A5-04-03"}:
            for attr_key in (
                "configured_eep",
                "detected_eep",
                "data_layout",
                "data_hex",
                "telegram_type",
                "event_triggered",
                "heartbeat",
                "temperature_raw_8bit",
                "temperature_raw_10bit",
                "humidity_raw_8bit",
            ):
                if attr_key in telegram.decoded:
                    self._attr_extra_state_attributes[attr_key] = telegram.decoded[attr_key]
            if self.key != "last_seen" and telegram.decoded.get("learn_telegram"):
                return

        if configured_eep == "A5-09-04" and self.key != "last_seen":
            verified = _decode_fco2tf65_from_telegram(telegram)
            if verified is not None:
                for attr_key in (
                    "data_hex",
                    "db3_humidity_raw",
                    "db2_co2_raw",
                    "db1_temperature_raw",
                    "db0_status_raw",
                    "telegram_type",
                ):
                    if attr_key in verified:
                        self._attr_extra_state_attributes[attr_key] = verified[attr_key]

                # A teach-in telegram has the same four-byte envelope as a data
                # telegram but carries no measurement. It must not reset any
                # FCO2TF65 entity.
                if verified.get("learn_telegram"):
                    return

                verified_key = "carbon_dioxide" if self.key in {"carbon_dioxide", "co2"} else self.key
                if verified_key not in verified:
                    return
                new_value = verified[verified_key]

                if verified_key == "carbon_dioxide":
                    try:
                        numeric_value = float(new_value)
                    except (TypeError, ValueError):
                        return
                    # A real indoor CO2 value cannot be 0 ppm. Some devices can
                    # briefly emit DB2=0 while starting up. Preserve the last
                    # valid reading instead of regressing the entity to zero.
                    if numeric_value <= 0:
                        _LOGGER.debug(
                            "Ignored empty FCO2TF65 CO2 frame for %s: decoded=%s",
                            self.device_config.get("name"),
                            verified,
                        )
                        return
                    self._last_valid_numeric_value = numeric_value

                self._value = self._apply_temperature_smoothing(new_value)
                self.schedule_update_ha_state()
                return

            # Compatibility fallback for transports that do not expose data_hex.
            if self.key == "carbon_dioxide" and "carbon_dioxide" not in telegram.decoded and "co2" in telegram.decoded:
                telegram.decoded["carbon_dioxide"] = telegram.decoded["co2"]

        if configured_eep == "A5-12-01":
            if _is_db0_typed_a5_12_01_meter(self.device_config):
                db0_meter_decoded = _decode_db0_typed_a5_12_01_meter(self.device_config, telegram.decoded)
                if db0_meter_decoded:
                    telegram.decoded.update(db0_meter_decoded)

            if self.key in {"energy_total", "counter"}:
                if not telegram.decoded.get("is_meter_reading", False):
                    return
                if not _meter_telegram_matches_config(self.device_config, telegram.decoded):
                    return
                if self.key not in telegram.decoded:
                    return
                try:
                    numeric_value = float(telegram.decoded[self.key])
                except (TypeError, ValueError):
                    return
                if self._last_valid_numeric_value is not None:
                    if numeric_value == 0 and self._last_valid_numeric_value > 0:
                        return
                    if numeric_value < self._last_valid_numeric_value:
                        return
                self._last_valid_numeric_value = numeric_value
                self._value = numeric_value
                self.schedule_update_ha_state()
                return

            if self.key == "last_seen":
                raw_seen = telegram.decoded.get("last_seen")
                if raw_seen is None:
                    raw_seen = datetime.now().astimezone().isoformat()
                self._value = _format_timestamp_seconds(raw_seen)
                self.schedule_update_ha_state()
                return

            if self.key == "current_power":
                if not _meter_telegram_matches_config(self.device_config, telegram.decoded):
                    return
                if telegram.decoded.get("is_power_reading", False) and "current_power" in telegram.decoded:
                    new_value = telegram.decoded["current_power"]
                elif "energy_total" in telegram.decoded:
                    derived_power = self._derive_power_from_energy_sample(telegram.decoded)
                    if derived_power is None:
                        return
                    new_value = derived_power
                else:
                    return
                self._value = new_value
                self.schedule_update_ha_state()
                return

        if self.key not in telegram.decoded:
            return

        new_value = telegram.decoded[self.key]
        if self.key in {"button_label_de", "button_position"}:
            new_value = _normalize_rocker_position(new_value)

        if self.key == "last_seen":
            new_value = _format_timestamp_seconds(new_value)

        if self.key == "hvac_mode":
            mode_map = {
                "heat": "Heizbetrieb",
                "heating": "Heizbetrieb",
                "off": "Aus",
                "cool": "Kuehlbetrieb",
                "cooling": "Kuehlbetrieb",
            }
            new_value = mode_map.get(str(new_value).lower(), new_value)

        if normalize_eep(self.device_config.get("eep")) == "A5-12-01" and self.key in {"energy_total", "counter"}:
            try:
                numeric_value = float(new_value)
            except (TypeError, ValueError):
                return

            # A5-12-01 meter channels are total-increasing. DSZ14DRS can emit
            # auxiliary/empty frames for the same EEP. Those frames must not
            # overwrite either the kWh value or the raw counter with 0.
            # Keep energy_total and Rohzaehler consistent: both only update on
            # valid, plausible meter telegrams for the configured tariff/channel.
            if self._last_valid_numeric_value is not None:
                if numeric_value == 0 and self._last_valid_numeric_value > 0:
                    _LOGGER.debug(
                        "Ignored zero A5-12-01 %s telegram for %s: last_valid=%s decoded=%s",
                        self.key,
                        self.device_config.get("name"),
                        self._last_valid_numeric_value,
                        telegram.decoded,
                    )
                    return
                if numeric_value < self._last_valid_numeric_value:
                    _LOGGER.debug(
                        "Ignored falling A5-12-01 %s telegram for %s: last_valid=%s new=%s decoded=%s",
                        self.key,
                        self.device_config.get("name"),
                        self._last_valid_numeric_value,
                        numeric_value,
                        telegram.decoded,
                    )
                    return

            self._last_valid_numeric_value = numeric_value

        # FUTH A5-10-12 humidity is shown as whole percent. Keep the
        # received fractional measurement in diagnostics and do not alter
        # the generic A5-10-12 decoder or other humidity devices.
        if (
            self.key == "humidity"
            and normalize_eep(self.device_config.get("eep")) == "A5-10-12"
            and is_futh(self.device_config)
        ):
            try:
                new_value = int(float(new_value) + 0.5)
            except (TypeError, ValueError):
                return
        self._value = self._apply_temperature_smoothing(new_value)
        self.schedule_update_ha_state()


    def _derive_power_from_energy_sample(self, decoded: dict[str, Any]) -> float | None:
        """Derive average power in W from consecutive kWh readings.

        This is primarily useful for F3Z14D/S0 style channels. We only derive a
        value from positive counter deltas. Stable/repeated counter telegrams do
        not force power to 0 because absence of a pulse in one short interval is
        not a reliable zero-power measurement.
        """
        try:
            energy_kwh = float(decoded.get("energy_total"))
        except (TypeError, ValueError):
            return None

        raw_ts = decoded.get("last_seen")
        try:
            if raw_ts is None:
                ts = datetime.now().timestamp()
            else:
                ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00")).timestamp()
        except Exception:
            ts = datetime.now().timestamp()

        previous_energy = self._last_energy_sample_for_power
        previous_ts = self._last_energy_sample_ts
        self._last_energy_sample_for_power = energy_kwh
        self._last_energy_sample_ts = ts

        if previous_energy is None or previous_ts is None:
            return None

        delta_kwh = energy_kwh - previous_energy
        delta_seconds = ts - previous_ts

        if delta_kwh <= 0 or delta_seconds <= 0:
            return None

        watts = delta_kwh * 3_600_000.0 / delta_seconds

        # Reject impossible spikes caused by parser/clock glitches. 1 MW is far
        # above realistic S0 channel loads in this integration context.
        if watts <= 0 or watts > 1_000_000:
            _LOGGER.debug(
                "Ignored implausible derived A5-12-01 power for %s: watts=%s delta_kwh=%s delta_seconds=%s decoded=%s",
                self.device_config.get("name"),
                watts,
                delta_kwh,
                delta_seconds,
                decoded,
            )
            return None

        return round(watts, 1)

    async def async_will_remove_from_hass(self) -> None:
        if getattr(self, "_remove_futh_temperature_listener", None) is not None:
            self._remove_futh_temperature_listener()
            self._remove_futh_temperature_listener = None
        if self._remove_listener:
            self._remove_listener()


class EltakoFTS14EMLastSeenSensor(EltakoYamlValueSensor):
    """Shared diagnostic timestamp for all input IDs of one FTS14EM."""

    def __init__(
        self,
        gateway,
        devices: list[dict[str, Any]],
        physical_key: str,
    ) -> None:
        super().__init__(gateway, devices[0], "last_seen", "Letztes Telegramm", None, None)
        self._sender_ids = {
            str(device.get("id") or "").strip().upper()
            for device in devices
            if device.get("id")
        }
        self._attr_unique_id = (
            f"{DOMAIN}_{gateway.entry_id}_fts14em_{slugify(physical_key)}_last_seen"
        )

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() not in self._sender_ids:
            return
        self._value = _format_timestamp_seconds(datetime.now().astimezone())
        self.schedule_update_ha_state()


class EltakoF4USM61BMode8ValueSensor(EltakoYamlValueSensor):
    """F4USM61B mode 8 values decoded directly from its A5-07-01 data frame."""

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return

        if self.key == "last_seen":
            self._value = _format_timestamp_seconds(datetime.now().astimezone())
            self.schedule_update_ha_state()
            return

        if telegram.decoded.get("learn_telegram") or telegram.decoded.get("learn"):
            return

        decoded = telegram.decoded
        data_hex = str(decoded.get("data_hex") or "").replace("-", "")
        try:
            payload = bytes.fromhex(data_hex)
        except ValueError:
            payload = b""

        if len(payload) == 4 and (payload[3] & 0x08):
            db3, _db2, db1, _db0 = payload
            supply_voltage = round(db3 / 255.0 * 5.1, 2)
            if db1 == 0xC8:
                movement_detection_mode = "halbautomatisch"
            elif db1 == 0xFF:
                movement_detection_mode = "vollautomatisch"
            elif db1 == 0x00:
                movement_detection_mode = "keine Bewegung"
            else:
                movement_detection_mode = f"0x{db1:02X}"
        else:
            supply_voltage = decoded.get("battery_voltage", decoded.get("voltage"))
            movement_detection_mode = decoded.get("movement_detection_mode")

        if self.key == "battery_voltage":
            value = decoded.get("battery_voltage", supply_voltage)
        elif self.key == "movement_detection_mode":
            value = decoded.get("movement_detection_mode", movement_detection_mode)
        elif self.key == "last_seen":
            value = decoded.get("last_seen") or datetime.now().astimezone().isoformat()
            value = _format_timestamp_seconds(value)
        else:
            value = decoded.get(self.key)

        if value is None:
            return
        self._value = value
        self.schedule_update_ha_state()


class EltakoF4USM61BLastSeenSensor(EltakoYamlValueSensor):
    """Last received telegram timestamp for F4USM61B D5 channel IDs."""

    def __init__(self, gateway, device: dict[str, Any]) -> None:
        super().__init__(
            gateway,
            device,
            "last_seen",
            "Letztes Telegramm",
            None,
            None,
        )

    def _handle_telegram(self, telegram) -> None:
        if str(telegram.sender_id).upper() != str(self.device_config.get("id")).upper():
            return

        self._value = _format_timestamp_seconds(datetime.now().astimezone())
        self.schedule_update_ha_state()


class EltakoValueSensor(EltakoBaseEntity, SensorEntity):
    def __init__(self, gateway, sender_id: str, name: str, key: str) -> None:
        super().__init__(gateway, sender_id, name)
        self.key = key
        self._value = None
        self._temperature_ema_alpha = 0.25
        self._temperature_ema_value = None
        self._remove_listener = gateway.register_listener(self._handle_telegram)

        if key == "temperature":
            self._attr_device_class = SensorDeviceClass.TEMPERATURE
            self._attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
            self._attr_suggested_unit_of_measurement = UnitOfTemperature.CELSIUS
        elif key == "voltage":
            self._attr_device_class = SensorDeviceClass.VOLTAGE
            self._attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
        elif key == "brightness":
            self._attr_device_class = SensorDeviceClass.ILLUMINANCE
            self._attr_native_unit_of_measurement = LUX_UNIT

    @property
    def native_value(self):
        return self._value

    def _handle_telegram(self, telegram) -> None:
        if self.key not in telegram.decoded:
            return
        value = telegram.decoded[self.key]
        if self.key == "temperature":
            try:
                raw = float(value)
                self._attr_extra_state_attributes = dict(getattr(self, "_attr_extra_state_attributes", {}) or {})
                self._attr_extra_state_attributes["raw_temperature"] = raw
                self._attr_extra_state_attributes["temperature_filter"] = "EMA alpha=0.25"
                if self._temperature_ema_value is None:
                    filtered = raw
                else:
                    filtered = (self._temperature_ema_alpha * raw) + ((1.0 - self._temperature_ema_alpha) * self._temperature_ema_value)
                self._temperature_ema_value = filtered
                value = round(filtered, 2)
            except (TypeError, ValueError):
                pass
        self._value = value
        self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if self._remove_listener:
            self._remove_listener()


def _remove_v170_window_raw_entities(hass, entry, devices) -> None:
    """Remove only the unsuffixed v170 raw sensor of a restored window profile."""
    registry = er.async_get(hass)
    for device in devices:
        if not isinstance(device, dict) or not _is_ffg7b_device(device):
            continue
        if normalize_platform(device.get("platform")) != "sensor":
            continue
        # Never touch other integrations or ambiguous duplicate diagnostic IDs.
        original = registry.async_get_entity_id(
            "sensor", DOMAIN, _yaml_entity_unique_id(entry.entry_id, device, "Fensterzustand")
        )
        original_entry = registry.async_get(original) if original else None
        if original_entry is None or original_entry.config_entry_id != entry.entry_id or original_entry.platform != DOMAIN:
            continue
        raw_uid = f"{DOMAIN}_{entry.entry_id}_{device_key(device)}"
        _remove_owned_legacy_sensor_entities(registry, entry, {raw_uid}, "v0.1.170 window raw fallback")
