"""Presentation localization must not affect IDs, options or user names."""
import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
import unittest

from test_upgrade_compatibility import KEY_FUNCTIONS, DOMAIN, load
from test_fks_sv_room_temperature import PKG, INTEGRATION, _load

loc = load("localization")
priority = _load(f"{PKG}.heating_priority", INTEGRATION / "heating_priority.py")
root = Path(INTEGRATION)
tree = ast.parse((root / "entity_base.py").read_text())
classes = [node for node in tree.body if isinstance(node, ast.ClassDef)
           and node.name in ("EltakoBaseEntity", "EltakoYamlEntity", "EltakoGatewayEntity")]
namespace = dict(KEY_FUNCTIONS, DOMAIN=DOMAIN, Any=Any, Entity=object, RestoreEntity=object,
                 DeviceInfo=dict, _is_flgtf_device=lambda d: d.get("device_type") == "FLGTF",
                 _device_option=lambda d,k,default=None: d.get(k,default),
                 display_label=loc.display_label, gateway_label=loc.gateway_label)
exec(compile(ast.Module(body=classes, type_ignores=[]), "entity_base.py", "exec"), namespace)


def gateway(language):
    return SimpleNamespace(entry_id="entry123", hass=SimpleNamespace(config=SimpleNamespace(language=language)))


class LocalizationTests(unittest.TestCase):
    def test_legacy_unique_ids_unchanged_in_both_languages(self):
        cls = namespace["EltakoYamlEntity"]
        device = dict(id="00-00-00-01", eep="A5-10-06", platform="climate", name="Wohnzimmer")
        for suffix, english in (("Priorität","Priority"), ("Betriebsart einlernen","Teach in operating mode"),
                                ("Letztes Telegramm","Last message"), ("Relais","Relay"),
                                ("Eingang E1","Input E1"), ("Nachtabsenkung","Night setback")):
            de, en = [cls(gateway(lang), device, suffix=suffix) for lang in ("de","en")]
            expected = f"{DOMAIN}_entry123_climate_00-00-00-01_a5-10-06_{suffix.lower().replace(' ','_')}"
            self.assertEqual(de._attr_unique_id, expected)
            self.assertEqual(en._attr_unique_id, expected)
            self.assertEqual(de._attr_name, "Wohnzimmer " + suffix)
            self.assertEqual(en._attr_name, "Wohnzimmer " + english)
            self.assertEqual(de._attr_extra_state_attributes, en._attr_extra_state_attributes)
        for lang in ("de","en"):
            entity = cls(gateway(lang), dict(device, name="Temperatur"))
            self.assertEqual(entity._attr_name, "Temperatur")  # imported name, not a suffix
            self.assertEqual(entity._attr_unique_id, f"{DOMAIN}_entry123_climate_00-00-00-01_a5-10-06")

    def test_shared_flgtf_and_gateway_labels(self):
        cls = namespace["EltakoYamlEntity"]
        device = dict(id="01-02-03-04", eep="A5-04-02", platform="sensor", name="FLGTF", device_type="FLGTF")
        de, en = [cls(gateway(lang), device, suffix="Luftfeuchtigkeit") for lang in ("de","en")]
        self.assertEqual(de._attr_unique_id, en._attr_unique_id)
        self.assertEqual((de._attr_name, en._attr_name), ("Luftfeuchtigkeit","Humidity"))
        cls = namespace["EltakoGatewayEntity"]
        de, en = [cls(gateway(lang), "Reconnect Gateway 1", "reconnect") for lang in ("de","en")]
        self.assertEqual(de._attr_unique_id,en._attr_unique_id)
        self.assertEqual(de._attr_name,"Gateway neu verbinden 1")

    def test_catalog_parity_and_legacy_priority_values(self):
        de,en,strings = [json.loads((root / path).read_text()) for path in
                         ("translations/de.json","translations/en.json","strings.json")]
        def paths(value, prefix=()):
            return {p for k,v in value.items() for p in (paths(v,prefix+(k,)) if isinstance(v,dict) else {prefix+(k,)})}
        self.assertEqual(paths(de), paths(en))
        self.assertEqual(en,strings)
        # HA's translation validator accepts only lower-case slug keys.
        # Legacy select options and raw state values remain unchanged, rather
        # than breaking existing automations by replacing them with slugs.
        self.assertEqual(list(priority.PRIORITY_OPTIONS.values()),
                         ["Zentral (C)", "Automatisch (A)", "Manuell (M)", "Begrenzt ±3 K (L)"])
        import re
        for catalog in (de,en):
            for path in paths(catalog["entity"]):
                if len(path) >= 2 and path[-2] == "state":
                    self.assertRegex(path[-1], r"^[a-z0-9](?:[a-z0-9_-]*[a-z0-9])?$")
            self.assertNotIn("state", catalog["entity"]["select"]["heating_priority"])
            self.assertNotIn("state", catalog["entity"]["sensor"]["operating_mode"])
        self.assertEqual(en["entity"]["sensor"]["window_state"]["state"]["geschlossen"],"Closed")

    def test_runtime_labels_and_error(self):
        de,en = gateway("de-DE"),gateway("en-GB")
        self.assertEqual(loc.display_label(en,"Gateway 1: FGW14 / FF-00 - 2 Geräte"),"Gateway 1: FGW14 / FF-00 - 2 devices")
        self.assertEqual(loc.display_label(en,"Isttemperatur"),"Current temperature")
        self.assertEqual(loc.display_label(de,"Isttemperatur"),"Isttemperatur")
        self.assertEqual(loc.localized_error(en,"ELTAKO Klima-Telegramm konnte nicht gesendet werden: E42"),"ELTAKO climate telegram could not be sent: E42")
        self.assertEqual(loc.localized_error(de,"Ungültige Rollladenposition"),"Ungültige Rollladenposition")
