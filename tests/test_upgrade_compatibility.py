"""Regression coverage for historical EEDTOY family profiles and FUTH address identity."""
import importlib.util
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

if __name__ == "__main__":
    unittest.main()
