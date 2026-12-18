from __future__ import annotations

from .localization import localized_error

from .model_identity import device_identity_text

import math

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import HVACMode
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
try:
    from homeassistant.components.climate.const import HVACAction
except Exception:  # pragma: no cover - older HA compatibility
    HVACAction = None
try:
    from homeassistant.components.climate.const import PRESET_ECO, PRESET_HOME, PRESET_SLEEP
except Exception:  # pragma: no cover - older HA compatibility
    PRESET_HOME = "home"
    PRESET_SLEEP = "sleep"
    PRESET_ECO = "eco"
try:
    from homeassistant.const import PRECISION_TENTHS
except Exception:  # pragma: no cover - older HA compatibility
    PRECISION_TENTHS = 0.1
from homeassistant.exceptions import HomeAssistantError
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval

try:
    from homeassistant.components.climate import ClimateEntityFeature
    _SUPPORT_TARGET_TEMPERATURE = ClimateEntityFeature.TARGET_TEMPERATURE
    _SUPPORT_PRESET_MODE = ClimateEntityFeature.PRESET_MODE
except Exception:  # pragma: no cover - older HA compatibility
    _SUPPORT_TARGET_TEMPERATURE = 1
    _SUPPORT_PRESET_MODE = 16

from .bus.eep_a5_10_06 import encode_a5_10_06_room_control_data, is_fhk61_230v_temperature_profile
from .heating_priority import (
    SIGNAL_HEATING_PRIORITY_TX, supports_heating_priority, is_fhk61_priority_device, is_futh_priority_device, heating_control_mode,
    default_priority_mode, priority_mode, set_priority_mode,
)
from .bus.eep_a5_20_01 import (
    encode_a5_20_01_temperature_setpoint_data,
    encode_a5_20_01_valve_position_data,
)
from .futh_profiles import is_futh, normalize_futh_devices, futh_temperature_channel
from .const import (
    CONF_DEVICES,
    DOMAIN,
    ROOM_TEMPERATURE_SOURCE_EXTERNAL,
    ROOM_TEMPERATURE_SOURCE_NATIVE,
    SIGNAL_ROOM_TEMPERATURE_UPDATED,
)
from .entity_base import EltakoYamlEntity, normalize_platform, _futh55ed_mode
from .bus.operating_mode import heating_operating_mode_family, configured_operating_mode_sender
from .fhk_climate import resolve_fhk_climate_mode
from .room_temperature import (
    is_room_temperature_assignable_device,
    resolve_room_temperature_config,
    room_temperature_device_kind,
    select_numeric_room_temperature,
    temperature_to_celsius,
)

_LOGGER = logging.getLogger(__name__)


def _coerce_ha_temperature_to_celsius(
    value: Any,
    *,
    min_c: float = 0.0,
    max_c: float = 40.0,
) -> float | None:
    """Validate the Celsius value handed to the entity by Home Assistant.

    Home Assistant's climate service converts from the installation's display
    unit to the entity's native temperature unit before calling
    ``async_set_temperature``.
    Because this entity declares Celsius, the value received here is already
    Celsius. A second Fahrenheit heuristic would corrupt legitimate service
    values and is therefore intentionally not performed.
    """
    if value is None:
        return None
    try:
        temp = float(value)
    except (TypeError, ValueError):
        return None
    return max(min_c, min(max_c, temp))


def _device_option(device: dict[str, Any], key: str, default: Any = None) -> Any:
    if key in device and device.get(key) is not None:
        return device.get(key)
    raw = device.get("raw") if isinstance(device.get("raw"), dict) else {}
    return raw.get(key, default)


def _futh_setpoint_half_degree(value: float) -> float:
    """Normalize a FUTH setpoint to the device's 0.5 Celsius adjustment grid.

    The A5-10-06 8-bit encoding maps a displayed 23.0 C to about 22.9 C.
    FUTH room temperatures use this same display grid. Other A5-10-06
    devices retain their original resolution.
    """
    return math.floor(float(value) * 2.0 + 0.5) / 2.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    data = {**entry.data, **entry.options}
    gateway = hass.data[DOMAIN][entry.entry_id]
    devices = normalize_futh_devices(data.get(CONF_DEVICES) or [])
    entities = [
        EltakoClimate(gateway, device, entry.options)
        for device in devices
        if isinstance(device, dict) and normalize_platform(device.get("platform")) == "climate"
    ]
    _LOGGER.info(
        "ELTAKO climate setup entry=%s imported_devices=%s climate_entities=%s",
        entry.entry_id,
        len(devices) if isinstance(devices, list) else 0,
        len(entities),
    )
    async_add_entities(entities)


class EltakoClimate(EltakoYamlEntity, ClimateEntity):
    _attr_translation_key = "controller"
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_hvac_mode = HVACMode.OFF
    # HA 2026.11+: expose native temperature properties without using deprecated names.
    # Earlier Core versions still use the previous climate API.
    if hasattr(ClimateEntity, "native_temperature_unit"):
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_TENTHS
    _attr_target_temperature_step = 0.5
    _attr_supported_features = _SUPPORT_TARGET_TEMPERATURE

    if not hasattr(ClimateEntity, "native_temperature_unit"):
        @property
        def temperature_unit(self):
            return UnitOfTemperature.CELSIUS

    @property
    def precision(self):
        return PRECISION_TENTHS

    @property
    def target_temperature_step(self):
        return 0.5

    def __init__(self, gateway, device: dict[str, Any], options: dict | None = None) -> None:
        super().__init__(gateway, device)
        self._eep = str(device.get("eep") or "").strip().upper()
        # Preserve the v0.1.163 A5-20-01 protocol path. The narrower flag is
        # used only for the new FKS-SV room-temperature UI feature so other
        # A5-20-01 climate profiles are not changed by this test version.
        self._is_fks_sv = self._eep == "A5-20-01"
        self._has_room_temperature_assignment = is_room_temperature_assignable_device(device)
        self._room_temperature_device_kind = room_temperature_device_kind(device)
        self._is_fks_hora = self._eep == "A5-20-04" and _futh55ed_mode(device) == "fks_hora"
        # Native device values are Celsius. Choose only the API available in Core.
        if hasattr(ClimateEntity, "native_temperature_unit"):
            self._attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        else:
            self._attr_temperature_unit = UnitOfTemperature.CELSIUS

        if self._is_fks_sv:
            self._attr_supported_features = _SUPPORT_TARGET_TEMPERATURE
            self._attr_preset_modes = []
            self._attr_min_temp = float(_device_option(device, "min_target_temperature", 8.0) or 8.0)
            self._attr_max_temp = float(_device_option(device, "max_target_temperature", 28.0) or 28.0)
            initial_target = _device_option(
                device,
                "initial_target_temperature",
                _device_option(device, "target_temperature", 20.0),
            )
            try:
                self._target_temperature = float(initial_target)
            except (TypeError, ValueError):
                self._target_temperature = 20.0
            self._target_temperature = max(self._attr_min_temp, min(self._attr_max_temp, self._target_temperature))
            self._attr_hvac_mode = HVACMode.HEAT
        elif self._is_fks_hora:
            self._attr_min_temp = float(_device_option(device, "min_target_temperature", 10.0) or 10.0)
            self._attr_max_temp = float(_device_option(device, "max_target_temperature", 30.0) or 30.0)
            initial_target = _device_option(
                device,
                "initial_target_temperature",
                _device_option(device, "target_temperature", 20.0),
            )
            try:
                self._target_temperature = float(initial_target)
            except (TypeError, ValueError):
                self._target_temperature = 20.0
            self._target_temperature = max(self._attr_min_temp, min(self._attr_max_temp, self._target_temperature))
            self._attr_hvac_mode = HVACMode.HEAT
            self._attr_supported_features = _SUPPORT_TARGET_TEMPERATURE
            self._attr_preset_modes = []
        else:
            self._attr_supported_features = _SUPPORT_TARGET_TEMPERATURE | _SUPPORT_PRESET_MODE
            self._attr_preset_modes = [PRESET_HOME, PRESET_SLEEP, PRESET_ECO]
            self._attr_preset_mode = PRESET_HOME
            self._attr_min_temp = float(_device_option(device, "min_target_temperature", 16.0) or 16.0)
            self._attr_max_temp = float(_device_option(device, "max_target_temperature", 25.0) or 25.0)
            # Home Assistant hides the temperature control when a climate
            # entity reports target_temperature=None.  Do not wait for the
            # first FHK actuator response: expose a usable setpoint immediately
            # and replace it later when valid feedback is received.
            initial_target = _device_option(
                device,
                "initial_target_temperature",
                _device_option(device, "target_temperature", 20.0),
            )
            try:
                self._target_temperature = float(initial_target)
            except (TypeError, ValueError):
                self._target_temperature = 20.0
            self._target_temperature = max(
                self._attr_min_temp,
                min(self._attr_max_temp, self._target_temperature),
            )

        self._fhk_heater_mode = "normal"
        raw_device = device.get("raw") if isinstance(device.get("raw"), dict) else {}
        model_text = device_identity_text(device)
        # FUTH55D/FUTH55ED/FUTH65D use their own A5-10-06 room-controller
        # sensor telegrams.  Their actual measured values must never be
        # replaced by reflected HA controller transmissions (DB1=00 => 40 C).
        self._is_futh55_controller = (
            self._eep == "A5-10-06"
            and any(model in model_text for model in ("FUTH55", "FUTH65D"))
        )
        if self._is_futh55_controller:
            # The FUTH is a room-temperature/setpoint controller, not an FHK
            # actuator. C/A/M/L is exposed through a dedicated select entity.
            self._attr_hvac_modes = [HVACMode.HEAT]
            self._attr_hvac_mode = HVACMode.HEAT
            self._attr_supported_features = _SUPPORT_TARGET_TEMPERATURE
            self._attr_preset_modes = []
            self._attr_preset_mode = None
            # Documented FUTH setpoint adjustment range is 8..40 C.
            self._attr_min_temp = float(_device_option(device, "min_target_temperature", 8.0) if _device_option(device, "min_target_temperature", None) is not None else 8.0)
            self._attr_max_temp = float(_device_option(device, "max_target_temperature", 40.0) if _device_option(device, "max_target_temperature", None) is not None else 40.0)
            self._target_temperature = _futh_setpoint_half_degree(max(
                self._attr_min_temp,
                min(self._attr_max_temp, self._target_temperature),
            ))
        self._is_fhk14 = (
            self._eep == "A5-10-06"
            and ("FHK14" in model_text or "F4HK14" in model_text or " FHK " in f" {model_text} ")
            and "FAE14LPR" not in model_text
        )
        # Physical H/K/HK setting is a configuration, not a radio command.
        self._active_hvac_mode = HVACMode.HEAT
        if self._is_fhk14:
            self._active_hvac_mode = HVACMode(resolve_fhk_climate_mode(device, options))
            self._attr_hvac_modes = [HVACMode.OFF, self._active_hvac_mode]
        self._is_fae14lpr = self._eep == "A5-10-06" and "FAE14LPR" in model_text
        self._is_fhk61u = self._eep == "A5-10-06" and "FHK61U" in model_text
        self._is_fhk61 = (
            self._eep == "A5-10-06" and "FHK61" in model_text
            and not self._is_fhk61u
        )
        self._is_fhk61_230v = is_fhk61_230v_temperature_profile(device)
        self._fhk61u_relay_on: bool | None = None
        self._fhk61_reported_mode: str | None = None
        self._fhk61_reported_mode_time: str | None = None
        # FHK14/F4HK14 report the A5-10-06 protocol value 40 °C when no
        # room-temperature sensor is learned. Keep this value visible until a
        # genuine actuator response provides a different room temperature.
        self._current_temperature = 40.0 if self._is_fhk14 else (0.0 if self._is_fae14lpr else None)
        self._has_genuine_current_temperature = False
        self._valve_position: int | None = None
        self._pending_command = bool(self._is_fks_sv or self._is_fks_hora)
        self._actuator_obstructed: bool | None = None
        self._window_open: bool | None = None
        self._contact_open: bool | None = None
        self._battery_low: bool | None = None
        self._temperature_sensor_failure: bool | None = None
        self._energy_storage_charged: bool | None = None
        self._energy_storage_capacity_sufficient: bool | None = None
        self._last_rx: str | None = None
        self._last_tx: str | None = None
        self._last_teach_in: str | None = None
        self._last_error: str | None = None
        self._successful_replies = 0

        # Shared room-temperature state. For FKS-SV, _internal_temperature is
        # the valve's own sensor. For A5-10-06 heating actuators it stores only
        # a genuine actuator-reported temperature; the established native/
        # learned room-sensor path itself is represented by current_temperature=None
        # in outgoing controller telegrams.
        self._internal_temperature: float | None = (
            self._current_temperature
            if self._room_temperature_device_kind == "a5_10_06"
            and self._has_genuine_current_temperature
            else None
        )
        self._external_temperature: float | None = None
        self._used_room_temperature: float | None = None
        self._configured_temperature_source = ROOM_TEMPERATURE_SOURCE_NATIVE
        self._actual_temperature_source: str | None = None
        self._temperature_source_status = "error"
        self._temperature_config_origin = "default"
        self._external_temperature_entity: str | None = None
        self._last_sent_room_temperature: float | None = None
        self._last_sent_target_temperature: float | None = None
        self._last_controller_telegram: str | None = None
        self._last_controller_response: str | None = None
        # Live TX evidence only; restored diagnostic strings must not suppress
        # physical setpoint changes after a restart.
        self._last_f64_target_tx: tuple[float, bytes] | None = None
        # Read target/source state only after preceding temperature writes have
        # completed, including a user target followed by a queued sensor update.
        self._temperature_command_lock = asyncio.Lock()

        self._control_reply_task = None
        self._teach_in_reply_task = None
        self._room_temperature_push_task = None
        self._room_temperature_push_pending = False
        self._futh_temperature = (
            futh_temperature_channel(gateway, device) if self._is_futh55_controller else None
        )
        self._remove_futh_temperature_listener = None
        self._remove_listener = gateway.register_listener(self._handle_telegram)
        self._remove_temperature_options_listener = None
        self._remove_external_temperature_listener = None
        self._remove_room_temperature_refresh_listener = None
        self._remove_heating_priority_listener = None


    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state is not None:
            attrs = last_state.attributes or {}
            try:
                restored_target = attrs.get("temperature")
                if restored_target is not None:
                    value = float(restored_target)
                    if self._attr_min_temp <= value <= self._attr_max_temp:
                        self._target_temperature = (
                            _futh_setpoint_half_degree(value)
                            if self._is_futh55_controller else value
                        )
            except (TypeError, ValueError):
                pass

            try:
                restored_current = attrs.get("current_temperature")
                restored_genuine = bool(attrs.get("genuine_current_temperature", False))
                if self._has_room_temperature_assignment:
                    if self._room_temperature_device_kind == "fks_sv":
                        restored_native = attrs.get(
                            "interne_fks_sv_temperatur",
                            attrs.get("native_raumtemperatur"),
                        )
                    else:
                        restored_native = attrs.get("interne_aktor_temperatur")
                        if restored_native is None and restored_genuine:
                            restored_native = restored_current
                    self._internal_temperature = temperature_to_celsius(
                        restored_native, "°C"
                    )
                    if self._room_temperature_device_kind == "a5_10_06":
                        self._has_genuine_current_temperature = bool(
                            restored_genuine and self._internal_temperature is not None
                        )
                elif restored_current is not None and getattr(self, "_futh_temperature", None) is None:
                    if self._is_fhk14 or self._is_fae14lpr:
                        if restored_genuine:
                            self._current_temperature = float(restored_current)
                            self._has_genuine_current_temperature = True
                        else:
                            self._current_temperature = 40.0 if self._is_fhk14 else 0.0
                            self._has_genuine_current_temperature = False
                    else:
                        self._current_temperature = (
                            _futh_setpoint_half_degree(float(restored_current))
                            if self._is_futh55_controller else float(restored_current)
                        )
            except (TypeError, ValueError):
                pass

            restored_hvac = str(last_state.state or "").lower()
            if restored_hvac == "heat" or (
                self._is_fhk14 and restored_hvac in {"cool", "heat_cool"}
            ):
                self._attr_hvac_mode = getattr(self, "_active_hvac_mode", HVACMode.HEAT)
            elif restored_hvac in {str(HVACMode.OFF), "off"}:
                self._attr_hvac_mode = HVACMode.OFF
            restored_preset = attrs.get("preset_mode")
            if restored_preset in (getattr(self, "_attr_preset_modes", None) or []):
                self._attr_preset_mode = restored_preset
            if self._room_temperature_device_kind == "a5_10_06":
                # A temperature-only refresh must not silently change the
                # heating mode that Home Assistant restored after a restart.
                if self._attr_hvac_mode == HVACMode.OFF:
                    self._fhk_heater_mode = "off"
                elif self._attr_preset_mode == PRESET_SLEEP:
                    self._fhk_heater_mode = "night_setback"
                elif self._attr_preset_mode == PRESET_ECO:
                    self._fhk_heater_mode = "setback"
                else:
                    self._fhk_heater_mode = "normal"

            if self._has_room_temperature_assignment:
                self._last_sent_room_temperature = temperature_to_celsius(
                    attrs.get("zuletzt_gesendete_isttemperatur"), "°C"
                )
                try:
                    restored_last_target = attrs.get("zuletzt_gesendete_solltemperatur")
                    if restored_last_target is not None:
                        self._last_sent_target_temperature = float(restored_last_target)
                except (TypeError, ValueError):
                    pass
                self._last_controller_telegram = attrs.get("letztes_controllertelegramm")
                self._last_controller_response = attrs.get("letzte_controllerantwort")

        if getattr(self, "_futh_temperature", None) is not None:
            self._current_temperature = self._futh_temperature.value
            self._remove_futh_temperature_listener = self._futh_temperature.subscribe(
                self._on_futh_temperature
            )

        if supports_heating_priority(self.device_config):
            self._remove_heating_priority_listener = async_dispatcher_connect(
                self.hass, SIGNAL_HEATING_PRIORITY_TX, self._on_heating_priority_changed
            )

        if self._has_room_temperature_assignment:
            self._remove_temperature_options_listener = async_dispatcher_connect(
                self.hass,
                SIGNAL_ROOM_TEMPERATURE_UPDATED,
                self._handle_temperature_options_updated,
            )
            self._rebind_external_temperature_listener()
            self._refresh_room_temperature_state()
            # An already-available source produces no new state_changed event
            # after restart. Only re-send if a valid previous HVAC state was
            # restored; do not guess the mode of a newly created actuator.
            if (
                last_state is not None
                and self._room_temperature_device_kind == "a5_10_06"
                and self._configured_temperature_source == ROOM_TEMPERATURE_SOURCE_EXTERNAL
                and self._external_temperature is not None
            ):
                self._schedule_a5_10_06_room_temperature_push()

    def _selected_priority(self) -> str | None:
        if not supports_heating_priority(self.device_config):
            return None
        if (
            not is_fhk61_priority_device(self.device_config)
            and not self._is_futh55_controller
            and heating_control_mode(self.device_config, self._entry_options()) != "learned_sensor"
        ):
            return None
        return priority_mode(self.device_config, self._entry_options())

    def _priority_send_keyword(self) -> str | None:
        # F64 has its own room-sensor profile; C/A/M/L only belongs to F65.
        # Keep saved F65 choices out of the external path. The F64 encoder
        # ignores this legacy priority keyword and supplies sensor DB0=0x0F.
        if self._room_temperature_device_kind == "a5_10_06" and not self._is_futh55_controller:
            source, _entity, _origin = resolve_room_temperature_config(
                self.device_config, self._entry_options()
            )
            if source == ROOM_TEMPERATURE_SOURCE_EXTERNAL and not self._is_fhk61_230v:
                return "auto"
        selected = self._selected_priority()
        if selected is None or selected == "manual":
            return None
        return {"central": "ha", "auto": "auto", "limit": "limit"}[selected]

    def _priority_manual_active(self) -> bool:
        # HA external temperature is a Function-64 controller; a stale saved
        # manual state must never prevent its periodic source updates.
        if self._room_temperature_device_kind == "a5_10_06" and not self._is_futh55_controller:
            source, _entity, _origin = resolve_room_temperature_config(
                self.device_config, self._entry_options()
            )
            if source == ROOM_TEMPERATURE_SOURCE_EXTERNAL and not self._is_fhk61_230v:
                return False
        return self._selected_priority() == "manual"

    def _on_heating_priority_changed(self, entry_id: str, device_id: str) -> None:
        if entry_id != self.gateway.entry_id:
            return
        if str(device_id).upper() != str(self.device_config.get("id") or "").upper():
            return
        if self._is_futh55_controller:
            if not self._priority_manual_active():
                self.hass.async_create_task(self._async_send_futh_priority())
            self.schedule_update_ha_state()
            return
        if not self._priority_manual_active():
            self._schedule_a5_10_06_room_temperature_push()
        self.schedule_update_ha_state()

    async def _async_send_futh_priority(self) -> None:
        # Send an ordinary setpoint with the newly selected C/A/L priority.
        # No imaginary actuator mode feedback is inferred from this TX.
        priority = self._priority_send_keyword()
        if priority is None or self._target_temperature is None:
            return
        ok = await self.gateway.async_send_actuator_command(
            self.device_config, "set_temperature",
            temperature=self._target_temperature,
            current_temperature=None,
            heater_mode="normal",
            controller_priority=priority,
        )
        if not ok:
            self._last_error = self.gateway.last_send_error or "FUTH-Priorität konnte nicht gesendet werden"
            self.schedule_update_ha_state()

    def _entry_options(self) -> dict[str, Any]:
        entry = self.hass.config_entries.async_get_entry(self.gateway.entry_id)
        return dict(entry.options) if entry is not None else {}

    def _read_external_temperature(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        attributes = getattr(state, "attributes", {}) or {}
        return temperature_to_celsius(
            getattr(state, "state", None),
            attributes.get("unit_of_measurement"),
        )

    def _native_a5_10_06_display_temperature(self) -> float | None:
        # A5-10-06's 40 C native DB1 marker and FAE's 0 C placeholder
        # are not physical measurements. Never present them as an Istwert.
        if not self._has_genuine_current_temperature:
            return None
        return temperature_to_celsius(self._internal_temperature, "°C")

    def _refresh_room_temperature_state(self) -> float | None:
        """Resolve configured source, fallback and displayed/current temperature."""
        if not self._has_room_temperature_assignment:
            return self._current_temperature

        source, entity_id, origin = resolve_room_temperature_config(
            self.device_config,
            self._entry_options(),
        )
        external = self._read_external_temperature(entity_id)
        internal = temperature_to_celsius(self._internal_temperature, "°C")

        if self._room_temperature_device_kind == "fks_sv":
            used, status, actual_source = select_numeric_room_temperature(
                source,
                external,
                internal,
            )
            displayed = used
        else:
            native_display = self._native_a5_10_06_display_temperature()
            if source == ROOM_TEMPERATURE_SOURCE_EXTERNAL and external is not None:
                used = external
                status = "normal"
                actual_source = ROOM_TEMPERATURE_SOURCE_EXTERNAL
                displayed = external
            elif source == ROOM_TEMPERATURE_SOURCE_EXTERNAL:
                used = None
                if self._a5_10_06_controller_profile() == "series14_f64":
                    # A missing HA value cannot change the physical F64
                    # assignment into a learned-sensor/F65 controller.
                    status = "error"
                    actual_source = None
                    displayed = None
                else:
                    status = "fallback"
                    actual_source = ROOM_TEMPERATURE_SOURCE_NATIVE
                    displayed = native_display
            else:
                used = None
                status = "normal"
                actual_source = ROOM_TEMPERATURE_SOURCE_NATIVE
                displayed = native_display

        self._configured_temperature_source = source
        self._temperature_config_origin = origin
        self._external_temperature_entity = entity_id
        self._external_temperature = external
        self._internal_temperature = internal
        self._used_room_temperature = used
        self._temperature_source_status = status
        self._actual_temperature_source = actual_source
        self._current_temperature = displayed
        return used if self._room_temperature_device_kind == "fks_sv" else displayed

    def _a5_10_06_controller_profile(self) -> str | None:
        """Choose the external sensor profile from configuration, not fallback."""
        if (
            self._room_temperature_device_kind == "a5_10_06"
            and heating_operating_mode_family(self.device_config) == "series14"
        ):
            source, _entity, _origin = resolve_room_temperature_config(
                self.device_config, self._entry_options()
            )
            if source == ROOM_TEMPERATURE_SOURCE_EXTERNAL:
                return "series14_f64"
        return None

    def _a5_10_06_outgoing_room_temperature(self) -> float | None:
        """Return numeric external temperature or None for native actuator control."""
        if self._room_temperature_device_kind != "a5_10_06":
            return None
        self._refresh_room_temperature_state()
        if (
            self._configured_temperature_source == ROOM_TEMPERATURE_SOURCE_EXTERNAL
            and self._external_temperature is not None
        ):
            # A5-10-06 DB1 encodes only 0..40 C. Preserve the external
            # measured value for display and diagnostics, but send the
            # nearest representable value (0 C) below freezing.
            return max(0.0, self._external_temperature)
        return None

    def _schedule_a5_10_06_room_temperature_push(self) -> None:
        if self._room_temperature_device_kind != "a5_10_06" or self._priority_manual_active():
            return
        # Coalesce rapid events but never lose the last update if a serial
        # send is still running. A later source change triggers a final send.
        self._room_temperature_push_pending = True
        if self._room_temperature_push_task is None or self._room_temperature_push_task.done():
            self._room_temperature_push_task = self.gateway.hass.async_create_task(
                self._async_flush_a5_10_06_room_temperature_push()
            )

    async def _async_flush_a5_10_06_room_temperature_push(self) -> None:
        while self._room_temperature_push_pending:
            self._room_temperature_push_pending = False
            try:
                await self._async_push_a5_10_06_room_temperature()
            except Exception:
                _LOGGER.exception(
                    "ELTAKO A5-10-06 room-temperature send failed: device=%s",
                    self.device_config.get("id"),
                )
                # Do not spin indefinitely on a disconnected gateway.
                # The next sensor/options change can schedule another attempt.

    async def _async_push_a5_10_06_room_temperature(self) -> None:
        """Push source changes immediately to mains-powered A5-10-06 actuators."""
        async with self._temperature_command_lock:
            if self._priority_manual_active():
                return
            current_temperature = self._a5_10_06_outgoing_room_temperature()
            controller_profile = self._a5_10_06_controller_profile()
            if controller_profile == "series14_f64" and current_temperature is None:
                self._last_error = "Externe Raumtemperatur nicht verfügbar; Temperaturtelegramm nicht gesendet."
                self.schedule_update_ha_state()
                return
            target = float(self._target_temperature or 20.0)
            heater_mode = (
                "off" if self._attr_hvac_mode == HVACMode.OFF
                else self._fhk_heater_mode
            )
            priority_keyword = self._priority_send_keyword()
            ok = await self.gateway.async_send_actuator_command(
                self.device_config,
                "set_temperature",
                temperature=target,
                current_temperature=current_temperature,
                heater_mode=heater_mode,
                **({"controller_priority": priority_keyword} if priority_keyword is not None else {}),
                **({"controller_profile": controller_profile} if controller_profile is not None else {}),
            )
            if ok:
                raw = self.device_config.get("raw") if isinstance(self.device_config.get("raw"), dict) else {}
                priority = priority_keyword or self.device_config.get("priority") or raw.get("priority")
                data = encode_a5_10_06_room_control_data(
                    target_temperature=target,
                    current_temperature=current_temperature,
                    hvac_mode=heater_mode,
                    priority=priority,
                    controller_profile=controller_profile,
                )
                timestamp = _now_iso()
                self._last_sent_room_temperature = current_temperature
                self._last_sent_target_temperature = target
                self._last_controller_telegram = data.hex("-").upper()
                self._last_controller_response = timestamp
                self._last_f64_target_tx = (
                    (target, bytes(data)) if controller_profile == "series14_f64" else None
                )
                self._last_error = None
            else:
                self._last_error = self.gateway.last_send_error or "unbekannter Fehler"
            self.schedule_update_ha_state()

    def _rebind_external_temperature_listener(self) -> None:
        if self._remove_external_temperature_listener is not None:
            self._remove_external_temperature_listener()
            self._remove_external_temperature_listener = None
        if self._remove_room_temperature_refresh_listener is not None:
            self._remove_room_temperature_refresh_listener()
            self._remove_room_temperature_refresh_listener = None

        if not self._has_room_temperature_assignment:
            return
        source, entity_id, _origin = resolve_room_temperature_config(
            self.device_config,
            self._entry_options(),
        )
        if source != ROOM_TEMPERATURE_SOURCE_EXTERNAL or not entity_id:
            return
        self._remove_external_temperature_listener = async_track_state_change_event(
            self.hass,
            [entity_id],
            self._handle_external_temperature_state_event,
        )
        if self._a5_10_06_controller_profile() == "series14_f64":
            # F64 enters sensor fault mode after an hour without a telegram.
            # Repeat valid measurements even when the HA value stays constant.
            self._remove_room_temperature_refresh_listener = async_track_time_interval(
                self.hass, self._handle_room_temperature_refresh, timedelta(minutes=15)
            )

    @callback
    def _handle_room_temperature_refresh(self, _now) -> None:
        if (
            self._a5_10_06_controller_profile() == "series14_f64"
            and self._last_f64_target_tx is not None
        ):
            # The serialized push revalidates the sensor before transmitting.
            # A new entity must not transmit its guessed initial target merely
            # because the timer fired before any restored/user target was sent.
            self._schedule_a5_10_06_room_temperature_push()

    @callback
    def _handle_external_temperature_state_event(self, _event) -> None:
        previous = (
            self._external_temperature,
            self._temperature_source_status,
            self._configured_temperature_source,
        )
        self._refresh_room_temperature_state()
        current = (
            self._external_temperature,
            self._temperature_source_status,
            self._configured_temperature_source,
        )
        if current != previous:
            self._schedule_a5_10_06_room_temperature_push()
        self.schedule_update_ha_state()

    @callback
    def _handle_temperature_options_updated(self, entry_id: str) -> None:
        if entry_id != self.gateway.entry_id or not self._has_room_temperature_assignment:
            return
        self._rebind_external_temperature_listener()
        self._refresh_room_temperature_state()
        _LOGGER.info(
            "ELTAKO room-temperature options applied: entry_id=%s device_id=%s "
            "source=%s external_entity=%s external_value=%s status=%s",
            entry_id,
            self.device_config.get("id"),
            self._configured_temperature_source,
            self._external_temperature_entity,
            self._external_temperature,
            self._temperature_source_status,
        )
        # FKS-SV must wait for the valve's next receive window. A5-10-06
        # Series-14 actuators are mains powered and can receive the update now.
        self._schedule_a5_10_06_room_temperature_push()
        self.schedule_update_ha_state()

    if hasattr(ClimateEntity, "native_temperature_unit"):
        @property
        def native_current_temperature(self):
            return self._current_temperature

        @property
        def native_target_temperature(self):
            return self._target_temperature
    else:
        @property
        def current_temperature(self):
            return self._current_temperature

        @property
        def target_temperature(self):
            return self._target_temperature

    @property
    def min_temp(self):
        return self._attr_min_temp

    @property
    def max_temp(self):
        return self._attr_max_temp

    @property
    def hvac_action(self):
        if not self._is_fks_sv or HVACAction is None:
            return None
        if self._attr_hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if self._valve_position is not None and self._valve_position > 0:
            return HVACAction.HEATING
        return HVACAction.IDLE

    @property
    def extra_state_attributes(self):
        base = dict(super().extra_state_attributes or {})
        fhk_mode_labels = {
            "normal": "Normalbetrieb",
            "night_setback": "Nachtabsenkung",
            "setback": "Absenkbetrieb",
            "off": "Aus / Frostschutz",
        }
        base["betriebsart_de"] = (
            "Heizbetrieb" if self._is_fks_sv and self._attr_hvac_mode == HVACMode.HEAT
            else "Aus" if self._is_fks_sv
            else fhk_mode_labels.get(self._fhk_heater_mode, "Unbekannt")
        )
        operating_family = heating_operating_mode_family(self.device_config)
        if operating_family is not None:
            base["betriebsart_sender_id"] = configured_operating_mode_sender(
                self.device_config, str(self.device_config.get("sender_id") or "")
            )
            base["betriebsart_einlernen"] = (
                "EEDTOY FG4 / Funktion 30" if operating_family == "series14"
                else "Separater Funk-Lernvorgang am FHK61"
            )
            base["betriebsart_aktor_bestaetigt"] = False
        base["protokoll_temperatureinheit"] = UnitOfTemperature.CELSIUS
        base["ha_temperatureinheit"] = str(self.hass.config.units.temperature_unit)
        if self._is_fhk14:
            base["heiz_kuehl_konfiguration"] = str(self._active_hvac_mode)
            base["heiz_kuehl_relais_bestaetigt"] = False
            if self._active_hvac_mode == HVACMode.COOL and self._fhk_heater_mode == "off":
                base["betriebsart_de"] = "Aus"
        if self._is_fhk14 or self._is_fae14lpr:
            base["genuine_current_temperature"] = self._has_genuine_current_temperature
        if self._is_fhk61u:
            base["relais_ein"] = self._fhk61u_relay_on
        if self._is_fhk61:
            base["fhk61_betriebsart_rueckmeldung"] = self._fhk61_reported_mode
            base["fhk61_betriebsart_rueckmeldung_zeit"] = self._fhk61_reported_mode_time
            base["fhk61_relaiszustand_bestaetigt"] = False
        if self._is_fks_sv:
            base.update(
                {
                    "controller_sender_id": self.device_config.get("sender_id"),
                    "room_temperature_entity": _device_option(
                        self.device_config, "room_temperature_entity"
                    ),
                    "ventilstellung": self._valve_position,
                    "befehl_ausstehend": self._pending_command,
                    "ventil_blockiert": self._actuator_obstructed,
                    "fenster_offen": self._window_open,
                    "kontakt_offen": self._contact_open,
                    "batterie_niedrig": self._battery_low,
                    "temperaturfehler": self._temperature_sensor_failure,
                    "energiespeicher_geladen": self._energy_storage_charged,
                    "energiereserve_ausreichend": self._energy_storage_capacity_sufficient,
                    "letzter_empfang": self._last_rx,
                    "letzte_antwort": self._last_tx,
                    "letztes_einlernen": self._last_teach_in,
                    "letzter_fehler": self._last_error,
                    "erfolgreiche_antworten": self._successful_replies,
                    "kommunikationsstatus": "verbunden" if self._last_rx else "Warten auf erstes FKS-SV-Telegramm",
                }
            )
        if self._has_room_temperature_assignment:
            configured_label = (
                "Extern"
                if self._configured_temperature_source == ROOM_TEMPERATURE_SOURCE_EXTERNAL
                else "Intern"
                if self._room_temperature_device_kind == "fks_sv"
                else "Bestehend / eingelernt"
            )
            actual_label = (
                "Extern"
                if self._actual_temperature_source == ROOM_TEMPERATURE_SOURCE_EXTERNAL
                else "Intern"
                if self._room_temperature_device_kind == "fks_sv"
                and self._actual_temperature_source == ROOM_TEMPERATURE_SOURCE_NATIVE
                else "Bestehend / eingelernt"
                if self._actual_temperature_source == ROOM_TEMPERATURE_SOURCE_NATIVE
                else None
            )
            status_label = {
                "normal": "Normalbetrieb",
                "fallback": "Fallback",
                "error": "Fehler",
            }.get(self._temperature_source_status, "Fehler")
            base.update(
                {
                    "controller_sender_id": self.device_config.get("sender_id"),
                    "room_temperature_entity": self._external_temperature_entity,
                    "temperaturquelle_konfiguriert": configured_label,
                    "temperaturquelle_konfigurationsursprung": self._temperature_config_origin,
                    "temperaturquelle_tatsaechlich": actual_label,
                    "externe_temperatur_entity": self._external_temperature_entity,
                    "aktuelle_externe_raumtemperatur": self._external_temperature,
                    "native_raumtemperatur": self._internal_temperature,
                    "verwendete_isttemperatur": self._used_room_temperature,
                    "zuletzt_gesendete_isttemperatur": self._last_sent_room_temperature,
                    "zuletzt_gesendete_solltemperatur": self._last_sent_target_temperature,
                    "letztes_controllertelegramm": self._last_controller_telegram,
                    "letzte_controllerantwort": self._last_controller_response,
                    "temperaturquellen_status": status_label,
                }
            )
            if self._room_temperature_device_kind == "fks_sv":
                base["interne_fks_sv_temperatur"] = self._internal_temperature
            elif self._room_temperature_device_kind == "a5_10_06":
                base["interne_aktor_temperatur"] = self._internal_temperature
                base["letzter_fehler"] = self._last_error
                # This is the value that can be encoded in DB1. The
                # external measurement above remains the genuine value.
                protocol_temperature = (
                    max(0.0, self._external_temperature)
                    if self._configured_temperature_source == ROOM_TEMPERATURE_SOURCE_EXTERNAL
                    and self._external_temperature is not None
                    else None
                )
                base["protokoll_isttemperatur"] = protocol_temperature
                base["protokoll_temperatur_begrenzt"] = (
                    self._external_temperature is not None
                    and self._configured_temperature_source == ROOM_TEMPERATURE_SOURCE_EXTERNAL
                    and self._external_temperature < 0.0
                )

        return base

    def _matches_sent_f64_target(self, telegram) -> bool:
        """Recognize the quantized target in a physical reply to our live F64 TX."""
        if self._a5_10_06_controller_profile() != "series14_f64" or self._last_f64_target_tx is None:
            return False
        decoded = telegram.decoded or {}
        if (
            not decoded.get("actuator_response")
            or decoded.get("tx_echo")
            or decoded.get("direction") == "to_actuator"
            or decoded.get("org") not in ("0x07", 0x07)
        ):
            return False
        physical_sender = str(decoded.get("physical_sender_id") or telegram.sender_id or "").upper()
        if physical_sender != str(self.device_config.get("id") or "").upper():
            return False
        data_hex = decoded.get("data_hex")
        if not isinstance(data_hex, str):
            return False
        try:
            data = bytes.fromhex(data_hex.replace("-", ""))
        except ValueError:
            return False
        requested_target, sent_data = self._last_f64_target_tx
        return bool(
            len(data) == 4
            and data[3] == 0x0F
            and len(sent_data) == 4
            and data[1] == sent_data[1]
            and self._target_temperature == requested_target
        )

    def _matches_physical_device(self, telegram) -> bool:
        sender = str(telegram.sender_id or "").upper()
        configured_ids = {
            str(self.device_config.get("id") or "").upper(),
            str(self.device_config.get("sender_id") or "").upper(),
        }
        sender_cfg = self.device_config.get("sender")
        if isinstance(sender_cfg, dict):
            configured_ids.add(str(sender_cfg.get("id") or "").upper())
        configured_ids.discard("")
        return sender in configured_ids

    def _on_futh_temperature(self, value) -> None:
        self._current_temperature = value
        self.schedule_update_ha_state()

    def _handle_telegram(self, telegram) -> None:
        channel = getattr(self, "_futh_temperature", None)
        if channel is not None and channel.update(telegram):
            # A5-10-12 is the sole source of current temperature; it must
            # never change the thermostat target or controller priority.
            return
        if self._is_fks_sv:
            self._handle_fks_sv_telegram(telegram)
            return
        if self._is_fks_hora:
            self._handle_fks_hora_telegram(telegram)
            return

        if str(telegram.sender_id).upper() not in {
            str(self.device_config.get("id")).upper(),
            str(self.device_config.get("sender_id")).upper(),
        }:
            return
        # A FUTH is a room controller, not an FHK actuator.  Its physical
        # sensor telegram carries actual/current and target temperatures.
        # HA sender echoes may contain synthetic 40 C in DB1 and must not
        # update either value or the FUTH's heating/preset state.
        decoded = telegram.decoded or {}
        if self._is_futh55_controller:
            if (
                str(telegram.sender_id).upper() != str(self.device_config.get("id") or "").upper()
                or decoded.get("tx_echo")
                or decoded.get("direction") in {"to_actuator", "tx", "controller"}
                or decoded.get("learn_telegram")
                or decoded.get("org") not in {"0x07", 0x07}
                or str(decoded.get("data_hex") or "").replace("-", "").upper()[-2:] != "0F"
            ):
                return
        # FHK61-family feedback is model specific; do not interpret a
        # controller TX echo as physical relay feedback.
        decoded = telegram.decoded or {}
        if self._is_fhk61u and decoded.get("fhk61_feedback_type") == "relay":
            self._fhk61u_relay_on = bool(decoded["fhk61_relay_on"])
            self.schedule_update_ha_state()
            return
        if self._is_fhk61 and decoded.get("fhk61_feedback_type") == "operating_mode":
            mode = str(decoded["fhk61_mode"])
            self._fhk61_reported_mode = mode
            self._fhk61_reported_mode_time = _now_iso()
            self._fhk_heater_mode = mode
            self._attr_hvac_mode = HVACMode.OFF if mode == "off" else HVACMode.HEAT
            self._attr_preset_mode = {
                "normal": PRESET_HOME, "night_setback": PRESET_SLEEP,
                "setback": PRESET_ECO,
            }.get(mode, self._attr_preset_mode)
            self.schedule_update_ha_state()
            return
        if (self._is_fhk61 or self._room_temperature_device_kind == "a5_10_06") and (
            decoded.get("tx_echo") or decoded.get("direction") == "to_actuator"
        ):
            # A local controller echo is not actuator feedback. In particular,
            # re-decoding the quantized target (25 -> 24.9) must not change the
            # setpoint sent on the next external room-temperature update.
            return
        if self._is_fhk61 and decoded.get("org") == "0x07":
            # Physical 4BS feedback provides telemetry, not preset changes.
            # Unlike an RPS status confirmation, DB3=0x00 carries no preset.
            # FHK61-230V reports DB1=0x7F in 4BS acknowledgements
            # (00-XX-7F-0F). This is a protocol marker, not a measured
            # room temperature. Keep the last genuine sensor temperature.
            # Other FHK61-family variants retain their existing handling.
            if "temperature" in decoded and decoded.get("actuator_response"):
                data_hex = str(decoded.get("data_hex") or "").replace("-", "").upper()
                is_fhk61_ack = (
                    self._is_fhk61_230v
                    and len(data_hex) == 8 and data_hex[4:6] == "7F"
                    and data_hex[6:8] == "0F"
                )
                if not is_fhk61_ack:
                    self._current_temperature = decoded["temperature"]
            self._last_rx = _now_iso()
            self.schedule_update_ha_state()
            return
        if "temperature" in telegram.decoded and channel is None:
            if self._is_fhk14 or self._is_fae14lpr:
                # A5-10-06 controller telegrams contain a synthetic DB1 value
                # (40 °C when no room sensor value is transmitted). Only a
                # genuine physical actuator response may update the native
                # temperature retained beside an optional external HA sensor.
                if self._matches_physical_device(telegram) and bool(telegram.decoded.get("actuator_response")):
                    value = temperature_to_celsius(telegram.decoded["temperature"], "°C")
                    if self._has_room_temperature_assignment:
                        self._internal_temperature = value
                    else:
                        self._current_temperature = value
                    self._has_genuine_current_temperature = value is not None
            else:
                received_temperature = telegram.decoded["temperature"]
                self._current_temperature = (
                    _futh_setpoint_half_degree(received_temperature)
                    if self._is_futh55_controller else received_temperature
                )
        if "target_temperature" in telegram.decoded and not self._matches_sent_f64_target(telegram):
            try:
                decoded_target = float(telegram.decoded["target_temperature"])
            except (TypeError, ValueError):
                decoded_target = None
            if decoded_target is not None and self._attr_min_temp <= decoded_target <= self._attr_max_temp:
                self._target_temperature = (
                    _futh_setpoint_half_degree(decoded_target)
                    if self._is_futh55_controller else decoded_target
                )
            elif self._target_temperature is None:
                self._target_temperature = self._attr_min_temp
        if self._is_futh55_controller:
            # DB3 of a FUTH A5-10-06 data telegram specifies night setback,
            # not an FHK actuator operating-mode command.
            self.schedule_update_ha_state()
            return
        neutral_series14_sensor_data = (
            (self._is_fhk14 or self._a5_10_06_controller_profile() == "series14_f64")
            and decoded.get("org") in ("0x07", 0x07)
            and decoded.get("heater_mode_code") == 0x00
        )
        # DB3=00 does not report an operating mode. This also occurs in
        # native FHK/F4HK actuator replies after an RPS OFF command.
        if "hvac_mode" in telegram.decoded and not neutral_series14_sensor_data:
            mode = str(telegram.decoded["hvac_mode"]).lower()
            self._attr_hvac_mode = (
                getattr(self, "_active_hvac_mode", HVACMode.HEAT)
                if mode == "heat" else HVACMode.OFF
            )
        heater_mode = telegram.decoded.get("heater_mode")
        if heater_mode is None:
            heating_mode = str(telegram.decoded.get("heating_mode") or "").lower()
            heater_mode = {
                "normal": "normal",
                "night_reduction": "night_setback",
                "reduced": "setback",
                "frost_protection": "off",
            }.get(heating_mode)
        if not neutral_series14_sensor_data and heater_mode in {"normal", "night_setback", "setback", "off"}:
            self._fhk_heater_mode = str(heater_mode)
            self._attr_hvac_mode = (
                HVACMode.OFF if heater_mode == "off"
                else getattr(self, "_active_hvac_mode", HVACMode.HEAT)
            )
            self._attr_preset_mode = {
                "normal": PRESET_HOME,
                "night_setback": PRESET_SLEEP,
                "setback": PRESET_ECO,
            }.get(str(heater_mode), self._attr_preset_mode)
        if self._room_temperature_device_kind == "a5_10_06":
            self._refresh_room_temperature_state()
        self.schedule_update_ha_state()

    def _handle_fks_sv_telegram(self, telegram) -> None:
        # TX echoes keep their controller sender ID in gateway.py and are also
        # explicitly marked direction=to_actuator. Never interpret them as valve
        # status, especially not DB2.0 as "Ventil blockiert".
        if not self._matches_physical_device(telegram):
            return
        decoded = telegram.decoded or {}
        if decoded.get("direction") == "to_actuator" or decoded.get("tx_echo"):
            return

        self._last_rx = _now_iso()
        if decoded.get("learn_telegram") or decoded.get("learn"):
            # Only answer a genuine bidirectional teach-in query. A response
            # telegram must never trigger another response loop.
            if decoded.get("learn_response"):
                self.schedule_update_ha_state()
                return
            if bool(_device_option(self.device_config, "auto_teach_in", True)):
                query = decoded.get("teach_in_query_data")
                if query is None:
                    data_hex = decoded.get("data_hex")
                    if data_hex:
                        try:
                            query = bytes.fromhex(str(data_hex).replace("-", ""))
                        except ValueError:
                            query = None
                if query is not None and (self._teach_in_reply_task is None or self._teach_in_reply_task.done()):
                    self._teach_in_reply_task = self.gateway.hass.async_create_task(
                        self._async_reply_fks_sv_teach_in(bytes(query))
                    )
            self.schedule_update_ha_state()
            return

        if "temperature" in decoded:
            if self._has_room_temperature_assignment:
                self._internal_temperature = temperature_to_celsius(
                    decoded.get("temperature"), "°C"
                )
            else:
                self._current_temperature = decoded.get("temperature")
        if "valve_position" in decoded:
            try:
                self._valve_position = int(decoded.get("valve_position"))
            except (TypeError, ValueError):
                self._valve_position = None
        for key, attr in (
            ("actuator_obstructed", "_actuator_obstructed"),
            ("window_open", "_window_open"),
            ("contact_open", "_contact_open"),
            ("battery_low", "_battery_low"),
            ("temperature_sensor_failure", "_temperature_sensor_failure"),
            ("energy_storage_charged", "_energy_storage_charged"),
            ("energy_storage_capacity_sufficient", "_energy_storage_capacity_sufficient"),
        ):
            if key in decoded:
                setattr(self, attr, bool(decoded.get(key)))

        self._refresh_room_temperature_state()
        self.schedule_update_ha_state()
        # Every genuine valve telegram opens the receive window. The controller
        # must answer every cycle, even when the HA target did not just change.
        if self._control_reply_task is None or self._control_reply_task.done():
            self._control_reply_task = self.gateway.hass.async_create_task(
                self._async_reply_fks_sv_control()
            )

    def _handle_fks_hora_telegram(self, telegram) -> None:
        """Handle physical A5-20-04 FKS-H/FKS-B status and open receive window."""
        if not self._matches_physical_device(telegram):
            return
        decoded = telegram.decoded or {}
        if decoded.get("direction") == "to_actuator" or decoded.get("tx_echo"):
            return

        self._last_rx = _now_iso()
        if decoded.get("learn_telegram") or decoded.get("learn"):
            # A5-20-04/FKS-H/FKS-B teach-in is bidirectional: the physical
            # valve sends the learn query and thereby opens its receive window.
            # Answer from the configured HA sender.id so the valve stores that
            # controller ID.
            query = decoded.get("teach_in_query_data")
            if query is None:
                data_hex = decoded.get("data_hex")
                if data_hex:
                    try:
                        query = bytes.fromhex(str(data_hex).replace("-", ""))
                    except ValueError:
                        query = None
            armed = self.gateway.consume_fks_hora_teach_in_arm(self.device_config)
            if armed and query is not None:
                if self._teach_in_reply_task is None or self._teach_in_reply_task.done():
                    self._teach_in_reply_task = self.gateway.hass.async_create_task(
                        self._async_reply_fks_hora_teach_in(bytes(query))
                    )
            elif query is not None:
                _LOGGER.info(
                    "FKS-H/FKS-B teach-in query received but HA teach-in button is not armed: device_id=%s",
                    self.device_config.get("id"),
                )
            self.schedule_update_ha_state()
            return

        if "temperature" in decoded and decoded.get("temperature") is not None:
            self._current_temperature = decoded.get("temperature")
        if "target_temperature" in decoded and decoded.get("target_temperature") is not None:
            try:
                local_target = float(decoded.get("target_temperature"))
                # When HA has a new setpoint waiting, this status telegram still
                # contains the valve's previous local target. Keep the pending
                # HA target so the reply in this receive window actually changes
                # the setpoint. After a successful reply, later valve status may
                # synchronize the target again.
                if (
                    not self._pending_command
                    and self._attr_min_temp <= local_target <= self._attr_max_temp
                ):
                    self._target_temperature = local_target
            except (TypeError, ValueError):
                pass
        if "valve_position" in decoded:
            try:
                self._valve_position = int(decoded.get("valve_position"))
            except (TypeError, ValueError):
                self._valve_position = None
        if "battery_low" in decoded:
            self._battery_low = bool(decoded.get("battery_low"))
        if "actuator_obstructed" in decoded:
            self._actuator_obstructed = bool(decoded.get("actuator_obstructed"))

        self.schedule_update_ha_state()
        # A5-20-04 valves are battery powered and accept one controller reply
        # in the receive window opened by their own telegram. Reply every cycle
        # with the current HA target, just like the documented FKS-H controller.
        if self._control_reply_task is None or self._control_reply_task.done():
            self._control_reply_task = self.gateway.hass.async_create_task(
                self._async_reply_fks_hora_control()
            )

    async def _async_reply_fks_hora_teach_in(self, query_data: bytes) -> None:
        ok = await self.gateway.async_send_fks_hora_teach_in_response(
            self.device_config,
            query_data=query_data,
            target_temperature=float(self._target_temperature or 20.0),
            valve_position=self._valve_position,
        )
        if ok:
            timestamp = _now_iso()
            self._last_teach_in = timestamp
            self._last_tx = timestamp
            self._last_error = None
            self._pending_command = False
            self._successful_replies += 1
        else:
            self._last_error = self.gateway.last_send_error or "unbekannter Fehler"
            self._pending_command = True
        self.schedule_update_ha_state()

    async def _async_reply_fks_hora_control(self) -> None:
        ok = await self.gateway.async_send_fks_hora_control_response(
            self.device_config,
            target_temperature=float(self._target_temperature or 20.0),
            valve_position=self._valve_position,
        )
        if ok:
            self._last_tx = _now_iso()
            self._last_error = None
            self._pending_command = False
            self._successful_replies += 1
        else:
            self._last_error = self.gateway.last_send_error or "unbekannter Fehler"
            self._pending_command = True
        self.schedule_update_ha_state()

    def _legacy_a5_20_01_room_temperature(self) -> float | None:
        """Preserve v0.1.163 YAML behavior for non-FKS A5-20-01 profiles."""
        entity_id = _device_option(self.device_config, "room_temperature_entity")
        if entity_id:
            state = self.gateway.hass.states.get(str(entity_id))
            if state is not None:
                attributes = getattr(state, "attributes", {}) or {}
                value = temperature_to_celsius(
                    getattr(state, "state", None),
                    attributes.get("unit_of_measurement"),
                )
                if value is not None:
                    return value
        return temperature_to_celsius(self._current_temperature, "°C")

    def _fks_sv_controller_data(self, room_temperature: float) -> bytes:
        """Build exactly the DB3..DB0 payload that the gateway will transmit."""
        hvac = str(self._attr_hvac_mode).lower()
        if hvac.endswith("off") or hvac == "off":
            return encode_a5_20_01_valve_position_data(
                valve_position=0,
                room_temperature=room_temperature,
            )
        return encode_a5_20_01_temperature_setpoint_data(
            target_temperature=float(self._target_temperature or 20.0),
            room_temperature=room_temperature,
            summer_mode=bool(_device_option(self.device_config, "summer_mode", False)),
        )

    def _mark_missing_fks_sv_room_temperature(self) -> None:
        self._last_error = (
            "Keine gueltige Raumtemperatur verfuegbar; "
            "Controllerantwort aus Sicherheitsgruenden nicht gesendet"
        )
        self._pending_command = True

    async def _async_reply_fks_sv_control(self) -> None:
        room_temperature = (
            self._refresh_room_temperature_state()
            if self._has_room_temperature_assignment
            else self._legacy_a5_20_01_room_temperature()
        )
        if room_temperature is None:
            # A5-20-01 DB2=0x00 means 40 °C. Never use it as a missing-value
            # sentinel; skipping this receive-window reply is safer.
            self._mark_missing_fks_sv_room_temperature()
            self.schedule_update_ha_state()
            return

        controller_data = self._fks_sv_controller_data(room_temperature)
        ok = await self.gateway.async_send_fks_sv_control_response(
            self.device_config,
            target_temperature=float(self._target_temperature or 20.0),
            room_temperature=room_temperature,
            hvac_mode=str(self._attr_hvac_mode),
        )
        if ok:
            timestamp = _now_iso()
            self._last_tx = timestamp
            self._last_controller_response = timestamp
            self._last_sent_room_temperature = room_temperature
            self._last_sent_target_temperature = float(self._target_temperature or 20.0)
            self._last_controller_telegram = controller_data.hex("-").upper()
            self._last_error = None
            self._pending_command = False
            self._successful_replies += 1
        else:
            self._last_error = self.gateway.last_send_error or "unbekannter Fehler"
            self._pending_command = True
        self.schedule_update_ha_state()

    async def _async_reply_fks_sv_teach_in(self, query_data: bytes) -> None:
        room_temperature = (
            self._refresh_room_temperature_state()
            if self._has_room_temperature_assignment
            else self._legacy_a5_20_01_room_temperature()
        )
        controller_data = (
            self._fks_sv_controller_data(room_temperature)
            if room_temperature is not None
            else None
        )
        ok = await self.gateway.async_send_fks_sv_teach_in_response(
            self.device_config,
            query_data=query_data,
            target_temperature=float(self._target_temperature or 20.0),
            room_temperature=room_temperature,
            hvac_mode=str(self._attr_hvac_mode),
        )
        if ok:
            timestamp = _now_iso()
            self._last_teach_in = timestamp
            self._last_tx = timestamp
            if room_temperature is not None and controller_data is not None:
                self._last_controller_response = timestamp
                self._last_sent_room_temperature = room_temperature
                self._last_sent_target_temperature = float(self._target_temperature or 20.0)
                self._last_controller_telegram = controller_data.hex("-").upper()
                self._last_error = None
                self._pending_command = False
                self._successful_replies += 1
            else:
                # Teach-in succeeded, but gateway intentionally omitted the
                # follow-up control telegram because no safe DB2 value existed.
                self._mark_missing_fks_sv_room_temperature()
        else:
            self._last_error = self.gateway.last_send_error or "unbekannter Fehler"
            self._pending_command = True
        self.schedule_update_ha_state()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode not in self._attr_hvac_modes:
            raise HomeAssistantError(localized_error(self.gateway, f"Nicht unterstuetzter HVAC-Modus: {hvac_mode}"))
        if self._is_fks_sv or self._is_fks_hora:
            # Do not transmit blindly: the battery-powered valve may be asleep.
            self._attr_hvac_mode = hvac_mode
            self._pending_command = True
            self.schedule_update_ha_state()
            return

        ok = await self.gateway.async_send_actuator_command(
            self.device_config,
            "set_hvac_mode",
            # FHK normal and OFF commands are identical for H, K and HK.
            hvac_mode=str(HVACMode.HEAT if self._is_fhk14 and hvac_mode != HVACMode.OFF else hvac_mode),
        )
        if not ok:
            detail = self.gateway.last_send_error or "unbekannter Fehler"
            raise HomeAssistantError(localized_error(self.gateway, f"ELTAKO Klima-Telegramm konnte nicht gesendet werden: {detail}"))
        self._attr_hvac_mode = hvac_mode
        if not self._is_fks_sv:
            self._fhk_heater_mode = "off" if hvac_mode == HVACMode.OFF else "normal"
            if hvac_mode != HVACMode.OFF:
                self._attr_preset_mode = PRESET_HOME
        self.schedule_update_ha_state()

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if self._is_fks_sv or self._is_fks_hora or preset_mode not in (self._attr_preset_modes or []):
            raise HomeAssistantError(localized_error(self.gateway, f"Nicht unterstuetzte ELTAKO-Betriebsart: {preset_mode}"))

        command_mode = {
            PRESET_HOME: "normal",
            PRESET_SLEEP: "night",
            PRESET_ECO: "setback",
        }[preset_mode]
        ok = await self.gateway.async_send_actuator_command(
            self.device_config,
            "set_preset_mode",
            preset_mode=command_mode,
        )
        if not ok:
            detail = self.gateway.last_send_error or "unbekannter Fehler"
            raise HomeAssistantError(localized_error(self.gateway, f"ELTAKO Betriebsart-Telegramm konnte nicht gesendet werden: {detail}"))
        self._attr_preset_mode = preset_mode
        self._attr_hvac_mode = getattr(self, "_active_hvac_mode", HVACMode.HEAT)
        self._fhk_heater_mode = {
            PRESET_HOME: "normal",
            PRESET_SLEEP: "night_setback",
            PRESET_ECO: "setback",
        }[preset_mode]
        self.schedule_update_ha_state()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = _coerce_ha_temperature_to_celsius(
            kwargs.get(ATTR_TEMPERATURE),
            min_c=float(self._attr_min_temp or 0),
            max_c=float(self._attr_max_temp or 40),
        )
        if temperature is None:
            raise HomeAssistantError(localized_error(self.gateway, "Keine gueltige Zieltemperatur uebergeben"))
        if self._is_futh55_controller:
            # The physical FUTH dial permits only half-degree setpoints.
            # Apply the same grid to service calls before sending, preserving
            # all existing controller-priority and serial-transport behavior.
            temperature = _futh_setpoint_half_degree(temperature)
            temperature = max(self._attr_min_temp, min(self._attr_max_temp, temperature))

        if self._is_fks_sv or self._is_fks_hora:
            # Battery-powered A5-20-01/A5-20-04 valves are normally asleep.
            # Store the target and answer after the next physical valve
            # telegram opens its receive window.
            self._target_temperature = temperature
            self._attr_hvac_mode = HVACMode.HEAT
            self._pending_command = True
            self.schedule_update_ha_state()
            return

        async with self._temperature_command_lock:
            heater_mode = self._fhk_heater_mode
            resume_series14_heating = (
                heating_operating_mode_family(self.device_config) == "series14"
                and (self._attr_hvac_mode == HVACMode.OFF or heater_mode == "off")
            )
            if heater_mode == "off" or resume_series14_heating:
                # A new target resumes normal operation. Series 14 also needs
                # its separate RPS operating-mode command below.
                heater_mode = "normal"

            outgoing_room_temperature = (
                self._a5_10_06_outgoing_room_temperature()
                if self._room_temperature_device_kind == "a5_10_06"
                else None
            )
            controller_profile = self._a5_10_06_controller_profile()
            if controller_profile == "series14_f64" and outgoing_room_temperature is None:
                self._last_error = "Externe Raumtemperatur nicht verfügbar; Temperaturtelegramm nicht gesendet."
                self.schedule_update_ha_state()
                raise HomeAssistantError(localized_error(self.gateway, self._last_error))
            was_manual = self._priority_manual_active()
            if was_manual:
                resume_priority = default_priority_mode(self.device_config, self._entry_options())
                outgoing_priority = "ha" if resume_priority == "central" else "auto"
            else:
                resume_priority = None
                outgoing_priority = self._priority_send_keyword()
            ok = await self.gateway.async_send_actuator_command(
                self.device_config,
                "set_temperature",
                temperature=temperature,
                current_temperature=outgoing_room_temperature,
                heater_mode=heater_mode,
                **({"controller_priority": outgoing_priority} if outgoing_priority is not None else {}),
                **({"controller_profile": controller_profile} if controller_profile is not None else {}),
            )
            if not ok:
                detail = self.gateway.last_send_error or "unbekannter Fehler"
                self._last_error = f"ELTAKO Temperatur-Telegramm konnte nicht gesendet werden: {detail}"
                self.schedule_update_ha_state()
                raise HomeAssistantError(localized_error(self.gateway, self._last_error))
            self._target_temperature = temperature
            if controller_profile != "series14_f64":
                self._last_f64_target_tx = None
            if self._room_temperature_device_kind == "a5_10_06":
                raw = self.device_config.get("raw") if isinstance(self.device_config.get("raw"), dict) else {}
                priority = outgoing_priority or self.device_config.get("priority") or raw.get("priority")
                data = encode_a5_10_06_room_control_data(
                    target_temperature=temperature,
                    current_temperature=outgoing_room_temperature,
                    hvac_mode=heater_mode,
                    priority=priority,
                    controller_profile=controller_profile,
                )
                self._last_sent_room_temperature = outgoing_room_temperature
                self._last_sent_target_temperature = temperature
                self._last_controller_telegram = data.hex("-").upper()
                self._last_controller_response = _now_iso()
                if controller_profile == "series14_f64":
                    self._last_f64_target_tx = (temperature, bytes(data))
            if resume_series14_heating:
                ok = await self.gateway.async_send_actuator_command(
                    self.device_config,
                    "set_hvac_mode",
                    hvac_mode=str(HVACMode.HEAT),
                )
                if not ok:
                    # Preserve the successful target TX without claiming HEAT
                    # after the separate operating-mode send failed.
                    self._attr_hvac_mode = HVACMode.OFF
                    self._fhk_heater_mode = "off"
                    detail = self.gateway.last_send_error or "unbekannter Fehler"
                    self._last_error = (
                        "ELTAKO Solltemperatur wurde gesendet, aber Normalbetrieb "
                        f"konnte nicht gesendet werden: {detail}"
                    )
                    self.schedule_update_ha_state()
                    raise HomeAssistantError(localized_error(self.gateway, self._last_error))
            self._attr_hvac_mode = getattr(self, "_active_hvac_mode", HVACMode.HEAT)
            if not self._is_fks_sv:
                self._fhk_heater_mode = heater_mode
                if heater_mode == "normal":
                    self._attr_preset_mode = PRESET_HOME
            if resume_priority is not None:
                set_priority_mode(self.hass, self.gateway.entry_id, self.device_config, resume_priority)
            self._last_error = None
            self.schedule_update_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        if getattr(self, "_remove_futh_temperature_listener", None) is not None:
            self._remove_futh_temperature_listener()
            self._remove_futh_temperature_listener = None
        self._room_temperature_push_pending = False
        for task in (
            self._control_reply_task,
            self._teach_in_reply_task,
            self._room_temperature_push_task,
        ):
            if task is not None and not task.done():
                task.cancel()
        if self._remove_external_temperature_listener is not None:
            self._remove_external_temperature_listener()
            self._remove_external_temperature_listener = None
        if self._remove_room_temperature_refresh_listener is not None:
            self._remove_room_temperature_refresh_listener()
            self._remove_room_temperature_refresh_listener = None
        if self._remove_heating_priority_listener is not None:
            self._remove_heating_priority_listener()
            self._remove_heating_priority_listener = None
        if self._remove_temperature_options_listener is not None:
            self._remove_temperature_options_listener()
            self._remove_temperature_options_listener = None
        if self._remove_listener:
            self._remove_listener()

