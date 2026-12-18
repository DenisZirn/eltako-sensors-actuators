from __future__ import annotations

from .localization import display_label, is_german

import logging
import re
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.components import persistent_notification
from homeassistant.const import CONF_NAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import FlowResult

try:
    from homeassistant.helpers import selector
except Exception:  # pragma: no cover - HA version dependent
    selector = None

from .const import (
    CONF_CONNECTION_KIND,
    CONF_DIAGNOSTICS_ENABLED,
    CONF_DEVICES,
    CONF_EXTERNAL_TEMPERATURE_ENTITY,
    CONF_ROOM_TEMPERATURE_DEVICE_ID,
    CONF_ROOM_TEMPERATURE_SOURCE,
    CONF_GATEWAY_TYPE,
    CONF_PORT,
    CONF_RELOAD_AFTER_SAVE,
    CONF_SELECTED_YAML_GATEWAY,
    CONF_SELECTED_YAML_GATEWAY_KEY,
    CONF_YAML_CONFIG,
    CONF_YAML_FILE_PATH,
    CONNECTION_KIND_ENOCEAN_USB,
    CONNECTION_KIND_RS485_BUS,
    CONNECTION_KIND_UNKNOWN,
    DOMAIN,
    ROOM_TEMPERATURE_SOURCE_EXTERNAL,
    ROOM_TEMPERATURE_SOURCE_NATIVE,
    GATEWAY_TYPE_AUTO,
    GATEWAY_TYPE_FAM_USB,
)
from .room_temperature import (
    is_room_temperature_assignable_device,
    normalize_enocean_id,
    resolve_room_temperature_config,
    room_temperature_device_kind,
    set_room_temperature_override,
    temperature_to_celsius,
)
from .fhk_climate import is_fhk14_climate, resolve_fhk_climate_mode, set_fhk_climate_mode
from .yaml_config import EltakoYamlError, list_eedtoy_yaml_gateways, parse_eedtoy_yaml

_LOGGER = logging.getLogger(__name__)
DEFAULT_NAME = "ELTAKO Sensors & Actuators"
MANUAL_PORT = "manual"
_BACK = "__back__"
# Fixed translated slots keep menu labels visible in modern Home Assistant.
# A page can show 12 actuators; further devices remain directly selectable.
_ROOM_TEMPERATURE_MENU_PAGE_SIZE = 12

_TTYS_RE = re.compile(r"^/dev/ttyS\d+$")


def _is_noise_serial_port(device: str, description: str | None, hwid: str | None) -> bool:
    """Filter built-in Linux serial ports that are not USB gateways."""
    return bool(_TTYS_RE.match(device))


def _normalize_usb_text(device: str, description: str | None, hwid: str | None) -> str:
    return " ".join([device or "", description or "", hwid or ""]).lower()


def _infer_connection_kind(device: str, description: str | None, hwid: str | None) -> str:
    """Infer the physical connection family from stable USB descriptors."""
    text = _normalize_usb_text(device, description, hwid)

    if "ftdi_ft232r_usb_uart" in text or "ft232r" in text or "ftdi" in text:
        return CONNECTION_KIND_RS485_BUS

    if "enocean_gmbh_enocean_programmer" in text or "enocean programmer" in text:
        return CONNECTION_KIND_ENOCEAN_USB

    if "enocean" in text:
        return CONNECTION_KIND_ENOCEAN_USB

    return CONNECTION_KIND_UNKNOWN


def _dedupe_group_key(port: Any) -> str:
    """Group multiple Linux interface nodes of the same physical USB device."""
    vid = getattr(port, "vid", None)
    pid = getattr(port, "pid", None)
    serial_number = getattr(port, "serial_number", None)
    device = str(getattr(port, "device", ""))
    description = getattr(port, "description", None)
    hwid = getattr(port, "hwid", None)
    kind = _infer_connection_kind(device, description, hwid)

    if kind == CONNECTION_KIND_ENOCEAN_USB and vid and pid and serial_number:
        return f"enocean:{vid}:{pid}:{serial_number}"

    return f"device:{device}"


def _interface_rank(port: Any) -> tuple[int, int, str]:
    """Return deterministic preference for multi-interface USB devices.

    FAM-USB / EnOcean Programmer V3.2 exposes two Linux interfaces. The
    usable ESP2 interface is if01; if00 is present but does not transmit the
    radio telegrams reliably. For this device family we must therefore always
    prefer the if01 node and, if available, the stable /dev/serial/by-id path.
    """
    device = str(getattr(port, "device", ""))
    description = getattr(port, "description", None)
    hwid = getattr(port, "hwid", None)
    text = " ".join([
        device,
        str(getattr(port, "name", "") or ""),
        str(description or ""),
        str(hwid or ""),
        str(getattr(port, "interface", "") or ""),
        str(getattr(port, "location", "") or ""),
    ]).lower()
    kind = _infer_connection_kind(device, description, hwid)
    by_id_rank = 0 if "/dev/serial/by-id/" in device.lower() else 1

    if kind == CONNECTION_KIND_ENOCEAN_USB:
        if "if01" in text or "interface 01" in text or "interface 1" in text:
            return (0, by_id_rank, device)
        if "if00" in text or "interface 00" in text or "interface 0" in text:
            return (5, by_id_rank, device)

    else:
        if "if00" in text or "interface 00" in text or "interface 0" in text:
            return (0, by_id_rank, device)
        if "if01" in text or "interface 01" in text or "interface 1" in text:
            return (1, by_id_rank, device)

    tty_match = re.search(r"ttyusb(\d+)$", device.lower())
    if tty_match:
        return (10 + int(tty_match.group(1)), by_id_rank, device)

    return (99, by_id_rank, device)


def _serial_gateway_hint(device: str, description: str | None, hwid: str | None) -> str:
    kind = _infer_connection_kind(device, description, hwid)

    if kind == CONNECTION_KIND_RS485_BUS:
        return "FAM14 / FGW14-USB RS485-Bus"

    if kind == CONNECTION_KIND_ENOCEAN_USB:
        return "FAM-USB / EnOcean USB-Gateway"

    return "ELTAKO Gateway"


def _friendly_serial_label(device: str, description: str | None, hwid: str | None) -> str:
    hint = _serial_gateway_hint(device, description, hwid)
    return f"{hint} - {device}"


def _list_serial_ports() -> dict[str, dict[str, str]]:
    """Return clean serial port metadata for the config/options flow."""
    choices: dict[str, dict[str, str]] = {}
    grouped: dict[str, list[Any]] = {}
    try:
        from .serial_ports_compat import list_ports
    except Exception as err:  # pragma: no cover - depends on HA runtime
        # Do not abort here. HA OS may still expose the stable
        # /dev/serial/by-id EnOcean Programmer path even when pyserial's port
        # enumeration is temporarily unavailable or incomplete.
        _LOGGER.warning("serialx list_ports unavailable, falling back to /dev/serial/by-id: %s", err)
        list_ports = None

    if list_ports is not None:
        for port in list_ports.comports(include_links=True):
            device = str(port.device)
            description = getattr(port, "description", None)
            hwid = getattr(port, "hwid", None)

            if _is_noise_serial_port(device, description, hwid):
                continue

            if _infer_connection_kind(device, description, hwid) == CONNECTION_KIND_UNKNOWN:
                continue

            grouped.setdefault(_dedupe_group_key(port), []).append(port)

        for ports in grouped.values():
            port = sorted(ports, key=_interface_rank)[0]
            device = str(port.device)
            description = getattr(port, "description", None)
            hwid = getattr(port, "hwid", None)
            choices[device] = {
                "label": _friendly_serial_label(device, description, hwid),
                "connection_kind": _infer_connection_kind(device, description, hwid),
            }

    # HA OS systems sometimes expose /dev/serial/by-id links even when
    # pyserial's include_links result is incomplete.  Add these links
    # explicitly and prefer them over volatile /dev/ttyUSB* entries pointing to
    # the same target.
    try:
        by_id_dir = Path("/dev/serial/by-id")
        if by_id_dir.exists():
            for link in sorted(by_id_dir.iterdir(), key=lambda x: str(x)):
                link_path = str(link)
                text = link_path.lower()
                kind = _infer_connection_kind(link_path, link.name, link_path)
                if kind == CONNECTION_KIND_UNKNOWN:
                    continue
                # For FAM-USB expose only if01 as the selectable stable port.
                if kind == CONNECTION_KIND_ENOCEAN_USB and "if01" not in text:
                    continue
                try:
                    target = link.resolve()
                    for existing in list(choices):
                        if "/dev/serial/by-id/" in existing:
                            continue
                        try:
                            if Path(existing).resolve() == target:
                                choices.pop(existing, None)
                        except Exception:
                            pass
                except Exception:
                    pass
                choices[link_path] = {
                    "label": _friendly_serial_label(link_path, link.name, link_path),
                    "connection_kind": kind,
                }
    except Exception as err:
        _LOGGER.debug("ELTAKO by-id serial scan failed: %s", err)

    # If a stable EnOcean Programmer if01 by-id entry is available, hide all
    # volatile /dev/ttyUSB* entries for the FAM-USB from the UI.  Linux may
    # renumber these nodes on every reboot, and showing them next to the stable
    # if01 symlink invites users to select an unstable port.  Keep /dev/ttyUSB*
    # only as an internal runtime fallback on systems that do not expose
    # /dev/serial/by-id.
    has_stable_enocean_if01 = any(
        key.startswith("/dev/serial/by-id/")
        and meta.get("connection_kind") == CONNECTION_KIND_ENOCEAN_USB
        and "if01" in key.lower()
        for key, meta in choices.items()
    )
    if has_stable_enocean_if01:
        for existing, meta in list(choices.items()):
            if existing.startswith("/dev/ttyUSB") and meta.get("connection_kind") == CONNECTION_KIND_ENOCEAN_USB:
                choices.pop(existing, None)

    return dict(sorted(choices.items(), key=lambda item: item[1]["label"]))


def _gateway_type_for_connection_kind(connection_kind: str) -> str:
    if connection_kind == CONNECTION_KIND_ENOCEAN_USB:
        return GATEWAY_TYPE_FAM_USB
    return GATEWAY_TYPE_AUTO


def _default_entry_name(port: str, serial_ports: dict[str, dict[str, str]]) -> str:
    meta = serial_ports.get(port)
    if meta:
        return meta["label"]
    if port and port != MANUAL_PORT:
        return f"ELTAKO Gateway - {port}"
    return DEFAULT_NAME


def _manual_port_default(current_port: str, port_choices: dict[str, str]) -> str:
    return "" if current_port in port_choices else current_port


def _yaml_field() -> Any:
    if selector is not None:
        try:
            return selector.TextSelector(
                selector.TextSelectorConfig(multiline=True, type=selector.TextSelectorType.TEXT)
            )
        except Exception:
            pass
    return str


def _gateway_choice_map(gateways) -> dict[str, str]:
    return {gateway.key: gateway.label for gateway in gateways}


def _temperature_entity_selector() -> Any:
    """Retain the sensor-domain selector for compatibility with HA versions."""
    if selector is not None:
        try:
            # The actual options dropdown is populated by
            # _temperature_entity_choices(), which applies strict temperature
            # metadata filtering and also supports unit-only MQTT sensors.
            return selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor")
            )
        except Exception:
            pass
    return str


def _temperature_source_choices(hass, device_kind: str | None) -> dict[str, str]:
    language = str(getattr(getattr(hass, "config", None), "language", "") or "").lower()
    if language.startswith("de"):
        native = (
            "Interner Temperatursensor des FKS-SV"
            if device_kind == "fks_sv"
            else "Bestehende / eingelernte Raumtemperaturquelle des Aktors"
        )
        return {
            ROOM_TEMPERATURE_SOURCE_NATIVE: native,
            ROOM_TEMPERATURE_SOURCE_EXTERNAL: "Externer Home-Assistant-Raumtemperatursensor",
        }
    native = (
        "Internal FKS-SV temperature sensor"
        if device_kind == "fks_sv"
        else "Existing / learned actuator room-temperature source"
    )
    return {
        ROOM_TEMPERATURE_SOURCE_NATIVE: native,
        ROOM_TEMPERATURE_SOURCE_EXTERNAL: "External Home Assistant room-temperature sensor",
    }


def _temperature_entity_choices(hass) -> dict[str, str]:
    """Return compatible HA temperature sensors plus an explicit back entry."""
    language = str(getattr(getattr(hass, "config", None), "language", "") or "").lower()
    choices: dict[str, str] = {
        _BACK: "← Zurück zur Temperaturquelle" if language.startswith("de") else "← Back to temperature source"
    }
    for state in sorted(hass.states.async_all("sensor"), key=lambda item: str(item.entity_id)):
        entity_id = str(getattr(state, "entity_id", "") or "")
        if not entity_id or not _is_temperature_entity_compatible(hass, entity_id):
            continue
        attrs = getattr(state, "attributes", {}) or {}
        friendly_name = str(attrs.get("friendly_name") or "").strip()
        label = f"{friendly_name} ({entity_id})" if friendly_name else entity_id
        choices[entity_id] = label
    return choices


def _is_temperature_entity_compatible(hass, entity_id: str) -> bool:
    """Allow only available temperature sensors with a usable measurement.

    Home Assistant retains device_class and unit_of_measurement metadata when
    state becomes "unavailable" or "unknown". Checking only the metadata
    wrongly includes those offline sensors in the assignment dropdown.
    The runtime already reads values through temperature_to_celsius; use the
    same validator here so UI choices cannot select a sensor that would be
    immediately rejected by the controller.
    """
    entity_id = str(entity_id or "").strip()
    if not entity_id.startswith("sensor."):
        return False
    state = hass.states.get(entity_id)
    if state is None:
        return False
    attrs = getattr(state, "attributes", {}) or {}
    device_class = str(attrs.get("device_class") or "").strip().lower()
    unit = str(attrs.get("unit_of_measurement") or "").strip().upper()
    temperature_metadata = device_class == "temperature" or unit in {
        "°C", "C", "CELSIUS", "°F", "F", "FAHRENHEIT"
    }
    if not temperature_metadata:
        return False
    return temperature_to_celsius(getattr(state, "state", None), unit) is not None


def _normalize_yaml_input(value: Any) -> str:
    """Normalize pasted/file YAML without changing meaningful indentation.

    Some copy/paste paths and older EEDTOY exports contain blank lines made
    only from tabs. PyYAML rejects those lines even though they carry no data.
    Remove whitespace from otherwise empty lines and keep all non-empty lines
    unchanged apart from trailing whitespace.
    """
    raw = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = ["" if not line.strip() else line.rstrip() for line in raw.split("\n")]
    return "\n".join(lines).strip()


def _yaml_error_key(err: Exception) -> str:
    """Return a precise UI error key for common EEDTOY YAML failures."""
    message = str(err).lower()
    if (
        "sender.id" in message
        or "controller-id-kollision" in message
        or "controller-id " in message and "bereits" in message
    ):
        return "sender_id_collision"
    if "\\t" in message or "tab" in message:
        return "invalid_yaml_tabs"
    return "invalid_yaml"


def _read_text_file(path: str, config_dir: str) -> str:
    """Read a YAML file below Home Assistant's actual config directory.

    Users can enter either a relative filename or the common UI aliases
    /config/... and /homeassistant/.... Both aliases are mapped to the config
    directory reported by Home Assistant before the containment check.
    """
    raw_text = str(path or "").strip()
    if not raw_text:
        raise ValueError("empty path")

    config_root = Path(config_dir).expanduser().resolve()
    raw_path = Path(raw_text).expanduser()

    if raw_path.is_absolute():
        parts = raw_path.parts
        alias_root = parts[1].lower() if len(parts) >= 2 else ""
        if alias_root in {"config", "homeassistant"}:
            relative = Path(*parts[2:]) if len(parts) > 2 else Path()
            candidate = (config_root / relative).resolve()
        else:
            candidate = raw_path.resolve()
    else:
        candidate = (config_root / raw_path).resolve()

    try:
        candidate.relative_to(config_root)
    except ValueError as err:
        raise ValueError("path outside config directory") from err

    if candidate == config_root or not candidate.exists() or not candidate.is_file():
        raise FileNotFoundError(str(candidate))

    return candidate.read_text(encoding="utf-8-sig")


class EltakoSensorsActuatorsConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Config flow for ELTAKO Sensors & Actuators."""

    VERSION = 8

    def __init__(self) -> None:
        self._pending_port: str | None = None
        self._pending_connection_kind: str = CONNECTION_KIND_UNKNOWN
        self._pending_gateway_type: str = GATEWAY_TYPE_AUTO
        self._pending_default_name: str = DEFAULT_NAME
        self._pending_unique_id: str | None = None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Step 1: select the physical gateway/port only."""
        errors: dict[str, str] = {}
        serial_ports = await self.hass.async_add_executor_job(_list_serial_ports)
        port_choices = {port: meta["label"] for port, meta in serial_ports.items()}
        port_choices[MANUAL_PORT] = display_label(self.hass, "Manuell eingeben / Netzwerkpfad")
        default_port = next(iter(serial_ports), MANUAL_PORT)

        if user_input is not None:
            selected_port = str(user_input[CONF_PORT])
            if selected_port == _BACK:
                return await self.async_step_init()
            manual_port = str(user_input.get("manual_port", "")).strip()
            port = manual_port if selected_port == MANUAL_PORT else selected_port.strip()

            if not port:
                errors[CONF_PORT] = "missing_port"
            else:
                connection_kind = serial_ports.get(selected_port, {}).get(
                    "connection_kind", CONNECTION_KIND_UNKNOWN
                )
                if connection_kind == CONNECTION_KIND_UNKNOWN:
                    # Manual/stale paths must still recover FAM-USB from the
                    # stable EnOcean Programmer path instead of silently
                    # falling back to gateway_type=auto.
                    connection_kind = _infer_connection_kind(port, port, port)
                gateway_type = _gateway_type_for_connection_kind(connection_kind)

                self._pending_port = port
                self._pending_connection_kind = connection_kind
                self._pending_gateway_type = gateway_type
                self._pending_default_name = _default_entry_name(selected_port, serial_ports)
                self._pending_unique_id = f"{connection_kind}:{port}"

                return await self.async_step_name()

        schema = vol.Schema(
            {
                vol.Required(CONF_PORT, default=default_port): vol.In(port_choices),
                vol.Optional("manual_port", default=""): str,
            }
        )

        return self.async_show_form(
            step_id="user",
            data_schema=schema,
            errors=errors,
            description_placeholders={"port_count": str(len(serial_ports))},
        )

    async def async_step_name(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Step 2: allow editing the auto-generated name."""
        if self._pending_port is None:
            return await self.async_step_user()

        errors: dict[str, str] = {}

        if user_input is not None:
            title = str(user_input.get(CONF_NAME, "")).strip() or self._pending_default_name
            await self.async_set_unique_id(self._pending_unique_id)
            self._abort_if_unique_id_configured()

            return self.async_create_entry(
                title=title,
                data={
                    CONF_NAME: title,
                    CONF_GATEWAY_TYPE: self._pending_gateway_type,
                    CONF_CONNECTION_KIND: self._pending_connection_kind,
                    CONF_PORT: self._pending_port,
                    CONF_YAML_CONFIG: "",
                    CONF_YAML_FILE_PATH: "",
                    CONF_DEVICES: [],
                    CONF_SELECTED_YAML_GATEWAY: None,
                    CONF_SELECTED_YAML_GATEWAY_KEY: "",
                },
            )

        schema = vol.Schema({vol.Optional(CONF_NAME, default=self._pending_default_name): str})
        return self.async_show_form(step_id="name", data_schema=schema, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry) -> config_entries.OptionsFlow:
        return EltakoSensorsActuatorsOptionsFlow()


class EltakoSensorsActuatorsOptionsFlow(config_entries.OptionsFlow):
    """Options flow for connection and EEDTOY YAML import."""

    def __init__(self) -> None:
        self._pending_yaml_text: str | None = None
        self._pending_yaml_path: str = ""
        self._pending_gateway_choices: dict[str, str] = {}
        self._pending_room_temperature_device_id: str | None = None
        self._room_temperature_menu_targets: dict[str, str] = {}
        self._room_temperature_menu_page = 0
        self._pending_fhk_climate_device_id: str | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        # Repair the transient "__back__" marker that an earlier v0.1.164 test
        # build could accidentally persist as the gateway port.
        if str(self.config_entry.options.get(CONF_PORT, "")) == _BACK:
            repaired_options = dict(self.config_entry.options)
            repaired_options.pop(CONF_PORT, None)
            self.hass.config_entries.async_update_entry(
                self.config_entry,
                options=repaired_options,
            )

        # Keep explicit localized labels so stale frontend translations cannot
        # leave the native HA menu blank.
        language = str(getattr(getattr(self.hass, "config", None), "language", "de") or "de").lower()
        is_de = language.startswith("de")
        return self.async_show_menu(
            step_id="main_menu",
            menu_options={
                "connection": "Gateway / seriellen Anschluss ändern" if is_de else "Change gateway / serial connection",
                "yaml": "EEDTOY YAML importieren oder ersetzen" if is_de else "Import or replace EEDTOY YAML",
                "room_temperature_assignment": "Raumtemperatursensor zuweisen" if is_de else "Assign room temperature sensor",
                "fhk_climate_configuration": (
                    "FHK14 / F4HK14 – Modus umstellen (HK, H, K)" if is_de
                    else "FHK14 / F4HK14 – Change mode (HK, H, K)"
                ),
                "diagnostics": "Funk / Bus Diagnose" if is_de else "Radio / bus diagnostics",
            },
        )

    async def async_step_main_menu(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Handle the native main menu step explicitly.

        Home Assistant can resume or reload an options flow using the step ID
        supplied to async_show_menu. Without this method it rejects the flow
        with "doesn't support step main_menu".
        """
        return await self.async_step_init(user_input)

    def _fhk_climate_devices(self) -> dict[str, dict[str, Any]]:
        devices = self._current_data().get(CONF_DEVICES) or []
        return {
            key: device
            for device in devices
            if is_fhk14_climate(device)
            and (key := normalize_enocean_id(device.get("id"))) is not None
        }

    async def async_step_fhk_climate_configuration(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        devices = self._fhk_climate_devices()
        if not devices:
            return self.async_abort(reason="no_fhk_climate_devices")
        errors = {}
        if user_input is not None:
            key = user_input.get("fhk_climate_device")
            if key in devices:
                self._pending_fhk_climate_device_id = key
                return await self.async_step_fhk_climate_direction()
            errors["base"] = "invalid_fhk_climate_device"
        labels = {key: f"{d.get('name') or d.get('device_type') or 'FHK'} ({key})"
                  for key, d in devices.items()}
        return self.async_show_form(
            step_id="fhk_climate_configuration",
            data_schema=vol.Schema({vol.Required("fhk_climate_device"): vol.In(labels)}),
            errors=errors,
        )

    async def async_step_fhk_climate_direction(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        device = self._fhk_climate_devices().get(self._pending_fhk_climate_device_id)
        if device is None:
            return await self.async_step_fhk_climate_configuration()
        language = str(getattr(self.hass.config, "language", "")).lower()
        labels = (
            {"heat": "H – Heizen", "cool": "K – Kühlen", "heat_cool": "HK – Heizen und Kühlen"}
            if language.startswith("de") else
            {"heat": "H – Heating", "cool": "K – Cooling", "heat_cool": "HK – Heating and cooling"}
        )
        errors = {}
        if user_input is not None:
            mode = user_input.get("fhk_climate_mode")
            if mode in labels:
                options = set_fhk_climate_mode(device, self.config_entry.options, mode)
                options[CONF_RELOAD_AFTER_SAVE] = True
                return self.async_create_entry(title="", data=options)
            errors["base"] = "invalid_fhk_climate_mode"
        return self.async_show_form(
            step_id="fhk_climate_direction",
            data_schema=vol.Schema({
                vol.Required("fhk_climate_mode", default=resolve_fhk_climate_mode(
                    device, self.config_entry.options
                )): vol.In(labels)
            }),
            description_placeholders={"device": str(device.get("name") or device.get("id"))},
            errors=errors,
        )

    def _current_data(self) -> dict[str, Any]:
        options = dict(self.config_entry.options)
        if str(options.get(CONF_PORT, "")) == _BACK:
            options.pop(CONF_PORT, None)
        return {**self.config_entry.data, **options}

    def _merged_options(self, updates: dict[str, Any]) -> dict[str, Any]:
        current_options = dict(self.config_entry.options)
        current_options.update(updates)
        return current_options

    def _notify_saved(self, device_count: int, gateway_label: str | None = None) -> None:
        german = is_german(self.hass)
        gateway_label = display_label(self.hass, gateway_label) if gateway_label else None
        gateway_line = ("\n\n" + ("Ausgewählter Gateway-Block: " if german else "Selected gateway block: ") + gateway_label) if gateway_label else ""
        suffix = ("Gerät" if device_count == 1 else "Geräte") if german else ("device" if device_count == 1 else "devices")
        message = (
            f"EEDTOY YAML wurde gespeichert. Importiert: {device_count} {suffix}.{gateway_line}\n\n"
            "Die Integration wird jetzt automatisch neu geladen; neue oder geänderte Entitäten erscheinen direkt."
        ) if german else (
            f"EEDTOY YAML saved. Imported: {device_count} {suffix}.{gateway_line}\n\n"
            "The integration will now reload automatically; new or modified entities will appear immediately."
        )
        persistent_notification.async_create(
            self.hass,
            message,
            title="ELTAKO Sensors & Actuators",
            notification_id=f"{DOMAIN}_yaml_saved_{self.config_entry.entry_id}",
        )


    def _room_temperature_devices(self) -> dict[str, dict[str, Any]]:
        devices = self._current_data().get(CONF_DEVICES) or []
        result: dict[str, dict[str, Any]] = {}
        for device in devices:
            if not is_room_temperature_assignable_device(device):
                continue
            normalized_id = normalize_enocean_id(device.get("id"))
            if normalized_id is None:
                continue
            result[normalized_id] = device
        return result

    def _room_temperature_assignment_text(self, device: dict[str, Any]) -> str:
        """Return a concise human-readable summary of the effective assignment."""
        source, entity_id, origin = resolve_room_temperature_config(
            device, self.config_entry.options
        )
        language = str(getattr(getattr(self.hass, "config", None), "language", "") or "").lower()
        is_de = language.startswith("de")

        if source == ROOM_TEMPERATURE_SOURCE_EXTERNAL and entity_id:
            return "Externer Sensor" if is_de else "External sensor"

        kind = room_temperature_device_kind(device)
        if kind == "fks_sv":
            return "Interner Sensor" if is_de else "Internal sensor"
        return "Eingelernter Sensor" if is_de else "Learned sensor"

    def _room_temperature_choices(self) -> dict[str, str]:
        devices = self._room_temperature_devices()
        raw_choices: list[tuple[str, str]] = []
        for device_id, device in devices.items():
            name = str(device.get("name") or device_id).strip() or device_id
            type_name = str(
                device.get("device_type")
                or (device.get("raw") if isinstance(device.get("raw"), dict) else {}).get("device_type")
                or ""
            ).strip()
            label = f"{name} – {type_name}" if type_name and type_name.upper() not in name.upper() else name
            assignment = self._room_temperature_assignment_text(device)
            raw_choices.append((device_id, f"{label} · {assignment}"))

        counts: dict[str, int] = {}
        for _device_id, label in raw_choices:
            counts[label] = counts.get(label, 0) + 1
        choices = {
            device_id: (f"{label} ({device_id})" if counts.get(label, 0) > 1 else label)
            for device_id, label in raw_choices
        }
        language = str(getattr(getattr(self.hass, "config", None), "language", "") or "").lower()
        choices[_BACK] = "← Zurück zum Hauptmenü" if language.startswith("de") else "← Back to main menu"
        return choices

    def _selected_room_temperature_device(self) -> dict[str, Any] | None:
        if not self._pending_room_temperature_device_id:
            return None
        return self._room_temperature_devices().get(self._pending_room_temperature_device_id)

    async def async_step_room_temperature_assignment(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Open one-click, translated menu rows for every compatible actuator.

        HA's current frontend resolves a list of menu step IDs through
        translations. Fixed step slots plus runtime placeholders provide
        dynamic device labels without untranslated/blank menu items.
        """
        device_choices = [
            (device_id, label)
            for device_id, label in self._room_temperature_choices().items()
            if device_id != _BACK
        ]
        page_size = _ROOM_TEMPERATURE_MENU_PAGE_SIZE
        page_count = max(1, (len(device_choices) + page_size - 1) // page_size)
        self._room_temperature_menu_page = min(
            max(0, self._room_temperature_menu_page), page_count - 1
        )
        start = self._room_temperature_menu_page * page_size
        visible = device_choices[start : start + page_size]

        self._room_temperature_menu_targets = {}
        menu_options: list[str] = []
        placeholders: dict[str, str] = {}
        for slot, (device_id, label) in enumerate(visible):
            step_key = f"room_temperature_device_{slot}"
            self._room_temperature_menu_targets[step_key] = device_id
            menu_options.append(step_key)
            placeholders[f"device_{slot}"] = label

        if self._room_temperature_menu_page > 0:
            menu_options.append("room_temperature_page_previous")
        if self._room_temperature_menu_page < page_count - 1:
            menu_options.append("room_temperature_page_next")
        menu_options.append("room_temperature_back_main")
        return self.async_show_menu(
            step_id="room_temperature_assignment",
            menu_options=menu_options,
            description_placeholders=placeholders,
        )

    async def async_step_room_temperature_page_next(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show the next page of compatible actuators."""
        self._room_temperature_menu_page += 1
        return await self.async_step_room_temperature_assignment()

    async def async_step_room_temperature_page_previous(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show the previous page of compatible actuators."""
        self._room_temperature_menu_page = max(0, self._room_temperature_menu_page - 1)
        return await self.async_step_room_temperature_assignment()

    async def async_step_room_temperature_back_main(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Return directly to the options main menu."""
        self._pending_room_temperature_device_id = None
        return await self.async_step_init()

    async def _async_select_room_temperature_menu_device(self, step_key: str) -> FlowResult:
        """Resolve one dynamic clickable actuator menu item."""
        selected = normalize_enocean_id(self._room_temperature_menu_targets.get(step_key))
        if selected is None or selected not in self._room_temperature_devices():
            return await self.async_step_room_temperature_assignment()
        self._pending_room_temperature_device_id = selected
        return await self.async_step_room_temperature_source()

    def __getattr__(self, name: str):
        """Dispatch dynamic Home Assistant menu rows without an extra OK click."""
        if name.startswith("async_step_room_temperature_device_"):
            step_key = name.removeprefix("async_step_")

            async def _device_step(user_input: dict[str, Any] | None = None) -> FlowResult:
                return await self._async_select_room_temperature_menu_device(step_key)

            return _device_step

        raise AttributeError(name)

    async def async_step_room_temperature_source(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Show one-click temperature-source choices with an active-state marker.

        A menu is intentionally used instead of a radio/select form so native
        selection and back navigation do not require an additional OK click.
        """
        device = self._selected_room_temperature_device()
        if device is None:
            return await self.async_step_room_temperature_assignment()

        kind = room_temperature_device_kind(device)
        labels = _temperature_source_choices(self.hass, kind)
        current_source, _entity_id, _origin = resolve_room_temperature_config(
            device, self.config_entry.options
        )
        language = str(getattr(getattr(self.hass, "config", None), "language", "") or "").lower()
        is_de = language.startswith("de")

        return self.async_show_menu(
            step_id="room_temperature_source",
            menu_options=[
                "room_temperature_source_native",
                "room_temperature_source_external",
                "room_temperature_back_actuators",
            ],
            description_placeholders={
                "current_assignment": self._room_temperature_assignment_text(device)
            },
        )

    def _validated_room_temperature_options(
        self,
        device: dict[str, Any],
        source: str,
        external_entity_id: str | None = None,
    ) -> dict[str, Any]:
        """Prepare and verify an override in this gateway's own options.

        FAM-USB devices can have IDs such as FF-F2-6C-82; a bus-only
        FGW14-USB configuration can use 00-00-00-02. Never infer the
        physical key from an actuator's display name or sender ID.
        """
        device_id = normalize_enocean_id(device.get("id"))
        if not device_id or device_id != self._pending_room_temperature_device_id:
            raise ValueError("Selected room-temperature device changed during options flow")
        options = set_room_temperature_override(
            self.config_entry.options,
            device_id,
            source,
            external_entity_id,
        )
        effective_source, effective_entity, origin = resolve_room_temperature_config(
            device, options
        )
        expected_entity = external_entity_id if source == ROOM_TEMPERATURE_SOURCE_EXTERNAL else None
        if (effective_source, effective_entity, origin) != (
            source, expected_entity, "ui"
        ):
            raise ValueError("Room-temperature assignment failed validation")
        _LOGGER.info(
            "ELTAKO temperature assignment prepared: entry_id=%s device_id=%s "
            "source=%s external_entity=%s",
            self.config_entry.entry_id,
            device_id,
            source,
            expected_entity,
        )
        return options

    async def async_step_room_temperature_source_native(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Save the native/learned temperature source with a single click."""
        device = self._selected_room_temperature_device()
        if device is None:
            return await self.async_step_room_temperature_assignment()

        options = self._validated_room_temperature_options(
            device, ROOM_TEMPERATURE_SOURCE_NATIVE
        )
        return self.async_create_entry(title="", data=options)

    async def async_step_room_temperature_source_external(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Open the compact entity dropdown directly, with no intermediate OK."""
        return await self.async_step_room_temperature_entity()

    async def async_step_room_temperature_back_actuators(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Navigate back to the actuator selection without saving changes."""
        return await self.async_step_room_temperature_assignment()

    async def async_step_room_temperature_entity(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Select one Home Assistant temperature sensor from a compact dropdown."""
        device = self._selected_room_temperature_device()
        if device is None:
            return await self.async_step_room_temperature_assignment()

        errors: dict[str, str] = {}
        source, entity_id, _origin = resolve_room_temperature_config(
            device, self.config_entry.options
        )
        default_entity = entity_id if source == ROOM_TEMPERATURE_SOURCE_EXTERNAL and entity_id else ""

        entity_choices = _temperature_entity_choices(self.hass)
        # Do not reinsert a legacy saved numeric/non-temperature entity into
        # the dropdown. The existing assignment remains stored until changed.

        if user_input is not None:
            selected = str(user_input.get(CONF_EXTERNAL_TEMPERATURE_ENTITY) or "").strip()
            if selected == _BACK:
                return await self.async_step_room_temperature_source()
            if not _is_temperature_entity_compatible(self.hass, selected):
                errors[CONF_EXTERNAL_TEMPERATURE_ENTITY] = "invalid_temperature_entity"
            else:
                try:
                    options = self._validated_room_temperature_options(
                        device, ROOM_TEMPERATURE_SOURCE_EXTERNAL, selected
                    )
                except ValueError:
                    _LOGGER.exception("ELTAKO external temperature assignment could not be saved")
                    errors[CONF_EXTERNAL_TEMPERATURE_ENTITY] = "invalid_temperature_entity"
                else:
                    return self.async_create_entry(title="", data=options)

        # If a previously assigned sensor is temporarily offline, preserve
        # the stored assignment. Do not silently preselect a different sensor
        # that could overwrite it if the user submits the form.
        default_choice = (
            default_entity
            if default_entity in entity_choices
            else _BACK if default_entity else next(
                (choice for choice in entity_choices if choice != _BACK),
                _BACK,
            )
        )

        return self.async_show_form(
            step_id="room_temperature_entity",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_EXTERNAL_TEMPERATURE_ENTITY,
                        default=default_choice,
                    ): vol.In(entity_choices)
                }
            ),
            errors=errors,
            description_placeholders={
                "current_assignment": self._room_temperature_assignment_text(device)
            },
        )


    async def async_step_diagnostics(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Configure diagnostics using directly clickable menu rows."""
        current_enabled = bool(self._current_data().get(CONF_DIAGNOSTICS_ENABLED, True))
        language = str(getattr(getattr(self.hass, "config", None), "language", "") or "").lower()
        is_de = language.startswith("de")

        return self.async_show_menu(
            step_id="diagnostics",
            menu_options=[
                "diagnostics_enable", "diagnostics_disable", "diagnostics_back_main"
            ],
            description_placeholders={
                "current_state": (
                    "aktiviert" if current_enabled else "deaktiviert"
                ) if is_de else ("enabled" if current_enabled else "disabled"),
            },
        )

    async def _async_set_diagnostics_enabled(self, enabled: bool) -> FlowResult:
        """Persist the global diagnostics setting immediately."""
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            options = dict(entry.options)
            options[CONF_DIAGNOSTICS_ENABLED] = enabled
            self.hass.config_entries.async_update_entry(entry, options=options)

        from .diagnostics import async_set_diagnostics_enabled
        await async_set_diagnostics_enabled(self.hass, enabled)
        return self.async_create_entry(
            title="",
            data=self._merged_options({CONF_DIAGNOSTICS_ENABLED: enabled}),
        )

    async def async_step_diagnostics_enable(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self._async_set_diagnostics_enabled(True)

    async def async_step_diagnostics_disable(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self._async_set_diagnostics_enabled(False)

    async def async_step_diagnostics_back_main(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        return await self.async_step_init()

    async def async_step_connection(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Configure the gateway port using the established form-style UI."""
        errors: dict[str, str] = {}
        serial_ports = await self.hass.async_add_executor_job(_list_serial_ports)
        port_choices = {port: meta["label"] for port, meta in serial_ports.items()}
        language = str(getattr(getattr(self.hass, "config", None), "language", "") or "").lower()
        port_choices[MANUAL_PORT] = (
            "Manuell eingeben / Netzwerkpfad"
            if language.startswith("de")
            else "Enter manually / network path"
        )

        data = self._current_data()
        current_port = str(data.get(CONF_PORT, MANUAL_PORT))
        default_port = current_port if current_port in port_choices else MANUAL_PORT
        default_manual = _manual_port_default(current_port, port_choices)

        if user_input is not None:
            selected_port = str(user_input[CONF_PORT])
            manual_port = str(user_input.get("manual_port", "")).strip()
            port = manual_port if selected_port == MANUAL_PORT else selected_port.strip()

            if not port:
                errors[CONF_PORT] = "missing_port"
            else:
                connection_kind = serial_ports.get(selected_port, {}).get(
                    "connection_kind", CONNECTION_KIND_UNKNOWN
                )
                if connection_kind == CONNECTION_KIND_UNKNOWN:
                    connection_kind = _infer_connection_kind(port, port, port)
                gateway_type = _gateway_type_for_connection_kind(connection_kind)

                yaml_text = str(data.get(CONF_YAML_CONFIG, "") or "")
                selected_gateway_key = str(data.get(CONF_SELECTED_YAML_GATEWAY_KEY, "") or "")
                try:
                    parsed = parse_eedtoy_yaml(
                        yaml_text,
                        connection_kind=connection_kind,
                        gateway_type=gateway_type,
                        selected_gateway_key=selected_gateway_key,
                    )
                except EltakoYamlError as err:
                    _LOGGER.warning("EEDTOY YAML reparse after connection change failed: %s", err)
                    errors["base"] = _yaml_error_key(err)
                else:
                    return self.async_create_entry(
                        title="",
                        data=self._merged_options(
                            {
                                CONF_PORT: port,
                                CONF_CONNECTION_KIND: connection_kind,
                                CONF_GATEWAY_TYPE: gateway_type,
                                CONF_DEVICES: parsed.devices,
                                CONF_SELECTED_YAML_GATEWAY: parsed.selected_gateway,
                                CONF_RELOAD_AFTER_SAVE: True,
                            }
                        ),
                    )

        schema = vol.Schema(
            {
                vol.Required(CONF_PORT, default=default_port): vol.In(port_choices),
                vol.Optional("manual_port", default=default_manual): str,
            }
        )

        return self.async_show_form(
            step_id="connection",
            data_schema=schema,
            errors=errors,
            description_placeholders={"port_count": str(len(serial_ports))},
        )


    async def _process_yaml_submission(
        self,
        yaml_text: str,
        yaml_path: str,
        *,
        error_field: str,
        connection_kind: str,
        gateway_type: str,
    ) -> tuple[FlowResult | None, dict[str, str]]:
        """Validate and store a YAML source selected by an explicit flow."""
        errors: dict[str, str] = {}
        normalized_text = _normalize_yaml_input(yaml_text)
        if not normalized_text:
            errors[error_field] = "yaml_source_required"
            return None, errors

        try:
            gateways = list_eedtoy_yaml_gateways(normalized_text)
        except EltakoYamlError as err:
            _LOGGER.warning("EEDTOY YAML import failed: %s", err)
            errors[error_field] = _yaml_error_key(err)
            return None, errors

        if not gateways:
            errors[error_field] = "no_devices_found"
            return None, errors

        if len(gateways) == 1:
            try:
                parsed = parse_eedtoy_yaml(
                    normalized_text,
                    connection_kind=connection_kind,
                    gateway_type=gateway_type,
                    selected_gateway_key=gateways[0].key,
                )
            except EltakoYamlError as err:
                _LOGGER.warning("EEDTOY YAML import failed: %s", err)
                errors[error_field] = _yaml_error_key(err)
                return None, errors

            self._notify_saved(len(parsed.devices), gateways[0].label)
            return (
                self.async_create_entry(
                    title="",
                    data=self._merged_options(
                        {
                            CONF_YAML_CONFIG: normalized_text,
                            CONF_YAML_FILE_PATH: yaml_path,
                            CONF_DEVICES: parsed.devices,
                            CONF_SELECTED_YAML_GATEWAY: parsed.selected_gateway,
                            CONF_RELOAD_AFTER_SAVE: True,
                            CONF_SELECTED_YAML_GATEWAY_KEY: gateways[0].key,
                        }
                    ),
                ),
                errors,
            )

        self._pending_yaml_text = normalized_text
        self._pending_yaml_path = yaml_path
        self._pending_gateway_choices = {key: display_label(self.hass, label) for key, label in _gateway_choice_map(gateways).items()}
        return await self.async_step_yaml_gateway(), errors

    async def async_step_yaml(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Choose one unambiguous YAML import source."""
        return self.async_show_menu(
            step_id="yaml",
            menu_options=["yaml_text", "yaml_file", "init"],
        )

    async def async_step_yaml_text(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Import YAML exclusively from the multiline text field."""
        data = self._current_data()
        current_yaml = str(data.get(CONF_YAML_CONFIG, "") or "")
        connection_kind = str(data.get(CONF_CONNECTION_KIND, CONNECTION_KIND_UNKNOWN))
        gateway_type = str(data.get(CONF_GATEWAY_TYPE, GATEWAY_TYPE_AUTO))
        errors: dict[str, str] = {}

        if user_input is not None:
            yaml_text = str(user_input.get(CONF_YAML_CONFIG, "") or "")
            result, errors = await self._process_yaml_submission(
                yaml_text,
                "",
                error_field=CONF_YAML_CONFIG,
                connection_kind=connection_kind,
                gateway_type=gateway_type,
            )
            if result is not None:
                return result

        schema = vol.Schema(
            {vol.Optional(CONF_YAML_CONFIG, default=current_yaml): _yaml_field()}
        )
        return self.async_show_form(step_id="yaml_text", data_schema=schema, errors=errors)

    async def async_step_yaml_file(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Import YAML exclusively from a file inside the HA config folder."""
        data = self._current_data()
        current_path = str(data.get(CONF_YAML_FILE_PATH, "") or "")
        connection_kind = str(data.get(CONF_CONNECTION_KIND, CONNECTION_KIND_UNKNOWN))
        gateway_type = str(data.get(CONF_GATEWAY_TYPE, GATEWAY_TYPE_AUTO))
        errors: dict[str, str] = {}

        if user_input is not None:
            yaml_path = str(user_input.get(CONF_YAML_FILE_PATH, "") or "").strip()
            if not yaml_path:
                errors[CONF_YAML_FILE_PATH] = "yaml_file_required"
            else:
                try:
                    yaml_text = await self.hass.async_add_executor_job(
                        _read_text_file,
                        yaml_path,
                        self.hass.config.path(),
                    )
                except FileNotFoundError:
                    errors[CONF_YAML_FILE_PATH] = "file_not_found"
                except ValueError:
                    errors[CONF_YAML_FILE_PATH] = "file_not_allowed"
                else:
                    result, errors = await self._process_yaml_submission(
                        yaml_text,
                        yaml_path,
                        error_field=CONF_YAML_FILE_PATH,
                        connection_kind=connection_kind,
                        gateway_type=gateway_type,
                    )
                    if result is not None:
                        return result

        schema = vol.Schema(
            {vol.Optional(CONF_YAML_FILE_PATH, default=current_path): str}
        )
        return self.async_show_form(step_id="yaml_file", data_schema=schema, errors=errors)

    async def async_step_yaml_gateway(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Select the gateway block when the imported YAML contains multiple gateways."""
        errors: dict[str, str] = {}
        data = self._current_data()
        current_key = str(data.get(CONF_SELECTED_YAML_GATEWAY_KEY, "") or "")
        default_key = current_key if current_key in self._pending_gateway_choices else next(iter(self._pending_gateway_choices), "")

        if not self._pending_yaml_text or not self._pending_gateway_choices:
            return await self.async_step_yaml()

        if user_input is not None:
            selected_key = str(user_input.get(CONF_SELECTED_YAML_GATEWAY_KEY, "") or "")
            if selected_key not in self._pending_gateway_choices:
                errors[CONF_SELECTED_YAML_GATEWAY_KEY] = "missing_gateway"
            else:
                try:
                    parsed = parse_eedtoy_yaml(
                        self._pending_yaml_text,
                        connection_kind=str(data.get(CONF_CONNECTION_KIND, CONNECTION_KIND_UNKNOWN)),
                        gateway_type=str(data.get(CONF_GATEWAY_TYPE, GATEWAY_TYPE_AUTO)),
                        selected_gateway_key=selected_key,
                    )
                except EltakoYamlError as err:
                    _LOGGER.warning("EEDTOY YAML gateway selection failed: %s", err)
                    errors["base"] = _yaml_error_key(err)
                else:
                    self._notify_saved(len(parsed.devices), self._pending_gateway_choices.get(selected_key))
                    return self.async_create_entry(
                        title="",
                        data=self._merged_options(
                            {
                                CONF_YAML_CONFIG: self._pending_yaml_text,
                                CONF_YAML_FILE_PATH: self._pending_yaml_path,
                                CONF_DEVICES: parsed.devices,
                                CONF_SELECTED_YAML_GATEWAY: parsed.selected_gateway,
                                CONF_RELOAD_AFTER_SAVE: True,
                                CONF_SELECTED_YAML_GATEWAY_KEY: selected_key,
                            }
                        ),
                    )

        schema = vol.Schema(
            {
                vol.Required(CONF_SELECTED_YAML_GATEWAY_KEY, default=default_key): vol.In(self._pending_gateway_choices),
            }
        )
        return self.async_show_form(step_id="yaml_gateway", data_schema=schema, errors=errors)
