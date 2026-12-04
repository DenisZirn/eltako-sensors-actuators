"""Regression for case-sensitive HA config entry IDs in FTR cleanup."""
import logging
from types import SimpleNamespace
from typing import Any
import unittest

from test_upgrade_compatibility import (
    DOMAIN, KEY_FUNCTIONS, Registry, entry, load, production_functions,
)

ftr = load("ftr_profiles")


class FtrFrostCleanupTests(unittest.TestCase):
    def test_only_obsolete_ftr_frost_entity_is_removed(self):
        entry_id = "01M7MTHGGP89NXDEQBDMWFPQFT"
        device = {
            "id": "05-25-57-D3", "eep": "A5-10-06",
            "platform": "sensor", "device_type": "FTR55ESB",
        }
        base = KEY_FUNCTIONS["device_key"](device)
        legacy = KEY_FUNCTIONS["legacy_device_key"](device)
        prefix = DOMAIN + "_" + entry_id + "_"
        frost = entry("binary_sensor.custom_frost", prefix + base + "_frostschutz", config_entry_id=entry_id)
        old_frost = entry("binary_sensor.legacy_frost", prefix + legacy + "_frostschutz", config_entry_id=entry_id)
        lower_frost = entry("binary_sensor.lower_frost", (prefix + base + "_frostschutz").lower(), config_entry_id=entry_id)
        temp = entry("sensor.custom_temperature", prefix + base + "_temperatur", config_entry_id=entry_id)
        target = entry("sensor.custom_setpoint", prefix + base + "_solltemperatur", config_entry_id=entry_id)
        non_ftr = dict(device, id="01-02-03-04", device_type="FUTH55")
        other = entry("binary_sensor.other_frost", prefix + KEY_FUNCTIONS["device_key"](non_ftr) + "_frostschutz", config_entry_id=entry_id)
        registry = Registry([frost, old_frost, lower_frost, temp, target, other])
        functions = production_functions("binary_sensor.py", {"_remove_obsolete_ftr_frost_binary_entities"}, {
            **KEY_FUNCTIONS, "Any": Any, "DOMAIN": DOMAIN,
            "er": SimpleNamespace(async_get=lambda hass: registry),
            "is_ftr_temperature_device": ftr.is_ftr_temperature_device,
            "_LOGGER": logging.getLogger(__name__),
        })
        functions["_remove_obsolete_ftr_frost_binary_entities"](None, SimpleNamespace(entry_id=entry_id), [device, non_ftr])
        self.assertEqual(set(registry.entities), {temp.entity_id, target.entity_id, other.entity_id})


if __name__ == "__main__":
    unittest.main()
