"""Regression coverage for historical EEDTOY family profiles and FUTH address identity."""
import ast
import importlib.util
import logging
import re
from types import SimpleNamespace
from typing import Any
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "eltako_sensors_actuators"
PACKAGE = "_eltako_upgrade_compat_test"
package = types.ModuleType(PACKAGE)
package.__path__ = [str(ROOT)]
sys.modules[PACKAGE] = package

def load(name):
    spec = importlib.util.spec_from_file_location(PACKAGE + "." + name, ROOT / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module

identity = load("model_identity")
futh = load("futh_profiles")


def production_functions(path, names, context):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert len(nodes) == len(names)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), path, "exec"), context)
    return context


class Registry:
    def __init__(self, entities):
        self.entities = {e.entity_id: e for e in entities}

    def async_get_entity_id(self, domain, platform, unique_id):
        return next((e.entity_id for e in self.entities.values()
                     if e.entity_id.split(".", 1)[0] == domain
                     and e.platform == platform and e.unique_id == unique_id), None)

    def async_update_entity(self, entity_id, new_unique_id):
        entity = self.entities[entity_id]
        occupied = self.async_get_entity_id(entity_id.split(".", 1)[0], entity.platform, new_unique_id)
        if occupied and occupied != entity_id:
            raise ValueError("unique ID already occupied")
        entity.unique_id = new_unique_id

    def async_remove(self, entity_id):
        del self.entities[entity_id]

    def async_get(self, entity_id):
        return self.entities.get(entity_id)


KEY_FUNCTIONS = production_functions("entity_base.py", {
    "normalize_platform", "normalize_eep", "_sanitize_unique_part", "device_key", "legacy_device_key"
}, {"Any": Any, "re": re})
DOMAIN = "eltako_sensors_actuators"
ENTRY = "test_entry"
PREFIX = DOMAIN + "_" + ENTRY + "_"

def entry(entity_id, uid, platform=DOMAIN, config_entry_id=ENTRY):
    return SimpleNamespace(entity_id=entity_id, unique_id=uid, platform=platform, config_entry_id=config_entry_id)

def migration(registry):
    return production_functions("__init__.py", {
        "_async_migrate_futh_v170_unique_ids", "_async_migrate_stable_entity_unique_ids"
    }, {**KEY_FUNCTIONS, "HomeAssistant": Any, "ConfigEntry": Any,
        "er": SimpleNamespace(async_get=lambda hass: registry), "DOMAIN": DOMAIN,
        "_LOGGER": logging.getLogger(__name__)})


class UpgradeCompatibilityTests(unittest.TestCase):
    def test_shared_window_family(self):
        for model in ("FTKE", "FFTE", "FFG7B"):
            for flag in (True, "true"):
                self.assertTrue(identity.is_window_contact_profile({
                    "id": "01-A4-2E-5B", "eep": "F6-10-00", "platform": "sensor",
                    "name": "Briefkasten", "device_type": model, "ffg7b_three_state": flag,
                }))
        self.assertFalse(identity.is_window_contact_profile({
            "eep": "D5-00-01", "device_type": "FTK", "ffg7b_three_state": True,
        }))

    def test_fbht_shared_export(self):
        common = {"eep": "A5-08-01", "device_type": "FBH55ESB", "fbht_temperature": True}
        self.assertTrue(identity.is_fbht_temperature_profile(dict(common, name="FBHT55ESB Flur")))
        self.assertFalse(identity.is_fbht_temperature_profile(dict(common, name="FBH55ESB Flur")))
        self.assertTrue(identity.is_fbht_temperature_profile({"device_type": "FBHT55ESB", "name": "Flur"}))
        self.assertFalse(identity.is_fbht_temperature_profile({"device_type": "F4USM61B", "name": "FBHT55ESB"}))

    def test_ftkb_shared_export(self):
        self.assertTrue(identity.has_ftkb_battery_profile({"device_type": "FTK", "name": "FTKB Fenster"}))
        self.assertTrue(identity.has_ftkb_battery_profile({"device_type": "FTKB-gr", "name": "Fenster"}))
        self.assertFalse(identity.has_ftkb_battery_profile({"device_type": "FTKE", "name": "FTKB Fenster"}))

    def test_futh_original_identity_not_copied_to_companion(self):
        old = {"id": "01-02-03-12", "eep": "A5-10-06", "platform": "climate", "device_type": "FUTH55"}
        result = futh.normalize_futh_devices([old])
        self.assertEqual(old["id"], "01-02-03-12")
        self.assertEqual(result[0]["id"], "01-02-03-01")
        self.assertEqual(result[0]["_registry_original_id"], old["id"])
        self.assertEqual(result[1]["id"], "01-02-03-12")
        self.assertNotIn("_registry_original_id", result[1])
        self.assertEqual(result[1]["futh_parent_id"], old["id"])

    def test_generic_type_does_not_hide_legacy_model(self):
        self.assertTrue(identity.is_model({"device_type": "F6-02-01", "name": "FRW-ws"}, "FRW"))


    def test_device_key_keeps_v169_address_and_explicit_uid(self):
        key = KEY_FUNCTIONS["device_key"]
        old = {"id": "01-02-03-12", "eep": "A5-10-06", "platform": "climate", "device_type": "FUTH55"}
        new = futh.normalize_futh_devices([old])[0]
        self.assertEqual(key(old), key(new))
        self.assertEqual(KEY_FUNCTIONS["legacy_device_key"](old), KEY_FUNCTIONS["legacy_device_key"](new))
        self.assertNotEqual(key(old), key(dict(old, id="01-02-03-01")))
        self.assertEqual(key(dict(old, unique_id="Custom-ID")), key(dict(new, unique_id="Custom-ID")))

    def test_registry_migration_preserves_user_entity_id_and_other_domains(self):
        key = KEY_FUNCTIONS["device_key"]
        old = {"id": "01-02-03-12", "eep": "A5-10-06", "platform": "climate", "device_type": "FUTH55"}
        new = futh.normalize_futh_devices([old])[0]
        old_uid = PREFIX + key(old)
        new_uid = PREFIX + key(dict(old, id="01-02-03-01"))
        climate = entry("climate.renamed_by_user", new_uid)
        sensor = entry("sensor.original", old_uid)
        other = entry("sensor.other_integration", new_uid, "other", "other")
        registry = Registry([climate, sensor, other])
        migration(registry)["_async_migrate_futh_v170_unique_ids"](None, SimpleNamespace(entry_id=ENTRY), [new])
        self.assertEqual(climate.unique_id, old_uid)
        self.assertEqual(climate.entity_id, "climate.renamed_by_user")
        self.assertEqual(sensor.unique_id, old_uid)
        self.assertEqual(other.unique_id, new_uid)

    def test_existing_v169_registry_entry_wins(self):
        key = KEY_FUNCTIONS["device_key"]
        old = {"id": "01-02-03-12", "eep": "A5-10-06", "platform": "climate", "device_type": "FUTH55"}
        new = futh.normalize_futh_devices([old])[0]
        old_uid = PREFIX + key(old)
        new_uid = PREFIX + key(dict(old, id="01-02-03-01"))
        original = entry("climate.original", old_uid)
        duplicate = entry("climate.original_2", new_uid)
        registry = Registry([original, duplicate])
        with self.assertLogs(level="WARNING"):
            migration(registry)["_async_migrate_futh_v170_unique_ids"](None, SimpleNamespace(entry_id=ENTRY), [new])
        self.assertEqual(original.unique_id, old_uid)
        self.assertEqual(duplicate.unique_id, new_uid)

    def test_legacy_migration_respects_entity_domain(self):
        old = {"id": "01-02-03-04", "eep": "F6-10-00", "platform": "sensor"}
        old_uid = PREFIX + KEY_FUNCTIONS["legacy_device_key"](old)
        new_uid = PREFIX + KEY_FUNCTIONS["device_key"](old)
        sensor = entry("sensor.custom", old_uid)
        binary = entry("binary_sensor.custom", new_uid)
        registry = Registry([sensor, binary])
        migration(registry)["_async_migrate_stable_entity_unique_ids"](None, SimpleNamespace(entry_id=ENTRY), [old])
        self.assertEqual(sensor.unique_id, new_uid)
        self.assertEqual(binary.unique_id, new_uid)
        self.assertEqual(set(registry.entities), {"sensor.custom", "binary_sensor.custom"})

    def test_generic_profile_metadata_does_not_hide_legacy_model(self):
        self.assertTrue(identity.is_model({
            "device_type": "F6-02-01", "profile_key": "F6-02-01", "name": "FRW-ws"
        }, "FRW"))

    def test_d5_battery_cleanup_protects_ambiguous_ftk_registry(self):
        old = {"id": "01-02-03-04", "eep": "D5-00-01", "platform": "sensor", "device_type": "FTK"}
        uid = PREFIX + KEY_FUNCTIONS["device_key"](old) + "_batteriespannung"
        existing = entry("sensor.battery_custom", uid)
        registry = Registry([existing])
        funcs = production_functions("sensor.py", {"_remove_obsolete_d5_battery_entities", "_remove_owned_legacy_sensor_entities"}, {
            **KEY_FUNCTIONS, "Any": Any, "er": SimpleNamespace(async_get=lambda hass: registry),
            "DOMAIN": DOMAIN, "technical_device_type": identity.technical_device_type,
            "_d5_00_01_has_battery_voltage": identity.has_ftkb_battery_profile,
            "_LOGGER": logging.getLogger(__name__),
        })
        cleanup = funcs["_remove_obsolete_d5_battery_entities"]
        cleanup(None, SimpleNamespace(entry_id=ENTRY), [old])
        self.assertIn(existing.entity_id, registry.entities)
        cleanup(None, SimpleNamespace(entry_id=ENTRY), [dict(old, device_type="FTKE")])
        self.assertNotIn(existing.entity_id, registry.entities)


    def test_futh_shared_temperature_is_filtered_once_per_telegram(self):
        old = {"id": "FF-97-42-01", "eep": "A5-10-06", "platform": "climate", "device_type": "FUTH55"}
        parent, hygro = futh.normalize_futh_devices([old])
        gateway = SimpleNamespace()
        climate_channel = futh.futh_temperature_channel(gateway, parent)
        sensor_channel = futh.futh_temperature_channel(gateway, hygro)
        self.assertIs(climate_channel, sensor_channel)
        self.assertEqual(sensor_channel.sender_id, "FF-97-42-12")
        climate_values, sensor_values = [], []
        climate_channel.subscribe(climate_values.append)
        sensor_channel.subscribe(sensor_values.append)
        def frame(sender, eep, **decoded):
            return SimpleNamespace(sender_id=sender, eep=eep, decoded=decoded)
        for temperature in (19.2, 20.0):
            telegram = frame("FF-97-42-12", "A5-10-12", temperature=temperature)
            self.assertTrue(climate_channel.update(telegram))
            self.assertTrue(sensor_channel.update(telegram))
        self.assertEqual(climate_values, [19.2, 19.4])
        self.assertEqual(sensor_values, climate_values)
        self.assertFalse(climate_channel.update(frame("FF-97-42-01", "A5-10-06", temperature=25)))
        self.assertFalse(climate_channel.update(frame("FF-97-43-12", "A5-10-12", temperature=30)))
        self.assertTrue(climate_channel.update(frame("FF-97-42-12", "A5-10-12", temperature=40, learn_telegram=True)))
        self.assertEqual(climate_channel.value, 19.4)
        self.assertIsNot(futh.futh_temperature_channel(SimpleNamespace(), parent), climate_channel)

    def test_futh_shared_temperature_restore_and_listener_removal(self):
        channel = futh.FuthTemperatureChannel("FF-97-42-12")
        values = []
        remove = channel.subscribe(values.append)
        channel.restore("19.2")
        channel.restore("30")
        self.assertEqual(values, [19.2])
        channel.update(SimpleNamespace(sender_id="FF-97-42-12", eep="A5-10-12", decoded={"temperature": 20.0}))
        self.assertEqual(values, [19.2, 20.0])
        channel.restore("19.2")
        remove()
        channel.update(SimpleNamespace(sender_id="FF-97-42-12", eep="A5-10-12", decoded={"temperature": 24.0}))
        self.assertEqual(channel.value, 21.0)
        self.assertEqual(values, [19.2, 20.0])

    def test_futh_explicit_hygrostat_shares_channel_without_changing_keys(self):
        old = {"id": "FF-97-42-01", "eep": "A5-10-06", "platform": "climate", "device_type": "FUTH55"}
        hygro = {"id": "FF-97-42-12", "eep": "A5-10-12", "platform": "sensor", "device_type": "FUTH55"}
        normalized = futh.normalize_futh_devices([old, hygro])
        self.assertEqual(len(normalized), 2)
        for original, new in zip((old, hygro), normalized):
            self.assertEqual(KEY_FUNCTIONS["device_key"](original), KEY_FUNCTIONS["device_key"](new))
            self.assertEqual(new["futh_temperature_sender_id"], "FF-97-42-12")
        self.assertEqual(len(futh.normalize_futh_devices(normalized)), 2)

if __name__ == "__main__":
    unittest.main()
