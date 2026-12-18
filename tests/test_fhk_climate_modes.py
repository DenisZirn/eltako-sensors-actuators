"""Isolated FHK14/F4HK14 heating/cooling configuration and runtime regressions."""
from __future__ import annotations

import json
from types import MethodType, SimpleNamespace
import unittest

from test_fks_sv_room_temperature import INTEGRATION, PKG, _load, eep10
from test_fhk61_family_feedback_runtime import _source_function
from test_series14_controller_echo import _entity, _telegram
from test_series14_temperature_mode import _entity as _command_entity, _HomeAssistantError, localization

fhk = _load(f"{PKG}.fhk_climate", INTEGRATION / "fhk_climate.py")


def _device(model="FHK14", address="FF-F2-6C-81"):
    return {"platform": "climate", "eep": "A5-10-06", "id": address,
            "device_type": model, "name": "Room"}


_modes = SimpleNamespace(HEAT="heat", COOL="cool", HEAT_COOL="heat_cool", OFF="off")
_globals = {"HVACMode": _modes, "PRESET_HOME": "home", "PRESET_ECO": "eco",
            "PRESET_SLEEP": "sleep", "HomeAssistantError": _HomeAssistantError,
            "localized_error": localization.localized_error}
# The production methods are executed, not rewritten test implementations.
_set_mode = _source_function("climate.py", "async_set_hvac_mode",
                             cls="EltakoClimate", globals=_globals)
_set_preset = _source_function("climate.py", "async_set_preset_mode",
                               cls="EltakoClimate", globals=_globals)


class FhkConfigurationTests(unittest.TestCase):
    def test_unconfigured_fhk_and_f4hk_default_to_hk(self):
        for model in ("FHK14", "F4HK14"):
            for options in (None, {}, {fhk.CONF_FHK_CLIMATE_MODES: {}}):
                self.assertEqual(fhk.resolve_fhk_climate_mode(_device(model), options), "heat_cool")

    def test_explicit_heating_and_cooling_choices_remain_unchanged(self):
        for model in ("FHK14", "F4HK14"):
            for mode in ("heat", "cool", "heat_cool"):
                device = _device(model)
                options = fhk.set_fhk_climate_mode(device, {}, mode)
                self.assertEqual(fhk.resolve_fhk_climate_mode(device, options), mode)

    def test_four_channels_and_gateway_options_are_independent(self):
        a = _device("F4HK14", "FF-F2-6C-81")
        b = _device("F4HK14", "FF-F2-6C-82")
        options = {"other": True}
        updated = fhk.set_fhk_climate_mode(a, options, "cool")
        updated = fhk.set_fhk_climate_mode(b, updated, "heat_cool")
        self.assertEqual(fhk.resolve_fhk_climate_mode(a, updated), "cool")
        self.assertEqual(fhk.resolve_fhk_climate_mode(b, updated), "heat_cool")
        self.assertEqual(fhk.resolve_fhk_climate_mode(a, options), "heat_cool")
        self.assertEqual(updated["other"], True)
        self.assertEqual(updated, json.loads(json.dumps(updated)))

    def test_non_fhk_profiles_and_unknown_modes_unchanged(self):
        for model in ("FAE14LPR", "FHK61", "FUTH55", "FTR55"):
            d = _device(model)
            d["name"] = "FHK14 Test"
            self.assertFalse(fhk.is_fhk14_climate(d))
            with self.assertRaises(ValueError):
                fhk.set_fhk_climate_mode(d, {}, "cool")
            self.assertEqual(fhk.resolve_fhk_climate_mode(d, {}), "heat")
        with self.assertRaises(ValueError):
            fhk.set_fhk_climate_mode(_device(), {}, "dry")
        self.assertEqual(fhk.resolve_fhk_climate_mode(
            _device(), {fhk.CONF_FHK_CLIMATE_MODES: {"FF-F2-6C-81": "bad"}}), "heat_cool")

    def test_menu_and_translation_keys_present(self):
        for name in ("strings.json", "translations/de.json", "translations/en.json"):
            options = json.loads((INTEGRATION / name).read_text())["options"]
            label = options["step"]["main_menu"]["menu_options"]["fhk_climate_configuration"]
            expected = ("Modus umstellen (HK, H, K)" if name.endswith("/de.json")
                        else "Change mode (HK, H, K)")
            self.assertEqual(label, f"FHK14 / F4HK14 – {expected}")
            self.assertIn("fhk_climate_mode", options["step"]["fhk_climate_direction"]["data"])
            self.assertIn("no_fhk_climate_devices", options["abort"])


class FhkMenuRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_main_menu_matches_language_translations(self):
        step = _source_function(
            "config_flow.py", "async_step_init", cls="EltakoSensorsActuatorsOptionsFlow",
            globals={"FlowResult": dict, "CONF_PORT": "port", "_BACK": "__back__"},
        )
        for language in ("de", "en"):
            with self.subTest(language=language):
                flow = SimpleNamespace(
                    config_entry=SimpleNamespace(options={}),
                    hass=SimpleNamespace(config=SimpleNamespace(language=language)),
                    async_show_menu=lambda **kwargs: kwargs,
                )
                result = await step(flow)
                labels = json.loads((INTEGRATION / f"translations/{language}.json").read_text())
                self.assertEqual(result["menu_options"], labels["options"]["step"]["main_menu"]["menu_options"])


class FhkModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_configured_mode_survives_off_preset_and_temperature_commands(self):
        for model in ("FHK14", "F4HK14"):
            for mode in ("heat", "cool", "heat_cool"):
                for source in ("native", "external"):
                    with self.subTest(model=model, mode=mode, source=source):
                        entity, gateway = _command_entity(model, source=source)
                        entity._active_hvac_mode = mode
                        entity._attr_hvac_modes = ["off", mode]
                        await _set_mode(entity, mode)
                        self.assertEqual(entity._attr_hvac_mode, mode)
                        self.assertEqual(gateway.calls[-1][2], {"hvac_mode": "heat"})
                        await _set_preset(entity, "eco")
                        self.assertEqual(entity._attr_hvac_mode, mode)
                        self.assertEqual(gateway.calls[-1][2], {"preset_mode": "setback"})
                        await _set_mode(entity, "off")
                        self.assertEqual(entity._attr_hvac_mode, "off")
                        self.assertEqual(gateway.calls[-1][2], {"hvac_mode": "off"})
                        await entity.async_set_temperature(temperature=22.0)
                        self.assertEqual(entity._attr_hvac_mode, mode)
                        self.assertEqual(gateway.calls[-1][2], {"hvac_mode": "heat"})
                        self.assertEqual(entity._target_temperature, 22.0)
                        self.assertEqual(eep10._mode_byte(gateway.calls[-1][2]["hvac_mode"]), 0x70)

    async def test_unconfigured_mode_is_rejected_without_send(self):
        entity, gateway = _command_entity()
        entity._active_hvac_mode = "cool"
        entity._attr_hvac_modes = ["off", "cool"]
        with self.assertRaises(_HomeAssistantError):
            await _set_mode(entity, "heat")
        self.assertFalse(gateway.calls)

    async def test_feedback_never_resets_cooling_to_heat(self):
        for model in ("FHK14", "F4HK14"):
            for mode in ("cool", "heat_cool"):
                for source in ("native", "external"):
                    with self.subTest(model=model, mode=mode, source=source):
                        entity, _, _ = _entity(model, source=source, native=20.1)
                        entity._active_hvac_mode = mode
                        entity._attr_hvac_mode = mode
                        entity._fhk_heater_mode = "normal"
                        entity._handle_telegram(_telegram(entity, "70-89-82-0F", physical=True))
                        self.assertEqual(entity._attr_hvac_mode, mode)
                        entity._handle_telegram(_telegram(entity, "50-89-82-0F", physical=True))
                        self.assertEqual(entity._attr_hvac_mode, mode)
                        self.assertEqual(entity._attr_preset_mode, "sleep")
                        await _set_mode_after_config(entity, "off")
                        entity._handle_telegram(_telegram(entity, "00-00-82-0F", physical=True))
                        self.assertEqual(entity._attr_hvac_mode, "off")

    async def test_restore_cooling_mode_without_changing_off(self):
        for last in ("off", "heat", "cool", "heat_cool"):
            entity, _, _ = _entity(source="native")
            entity._active_hvac_mode = "cool"
            entity.last_state = SimpleNamespace(state=last, attributes={})
            await entity.async_added_to_hass()
            self.assertEqual(entity._attr_hvac_mode, "off" if last == "off" else "cool")


async def _set_mode_after_config(entity, mode):
    entity._attr_hvac_modes = ["off", entity._active_hvac_mode]
    await _set_mode(entity, mode)
