"""Regression tests for F4USM61B motion input modes 3 and 6.

The hardware changes the transmitted A5-08-01 status in mode 6.  Both
modes therefore decode 0x0D as motion and 0x0F as no motion; software must
not invert mode 6 a second time.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from types import SimpleNamespace
import unittest


BINARY_SENSOR_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "eltako_sensors_actuators"
    / "binary_sensor.py"
)


def _load_telegram_handler():
    source = BINARY_SENSOR_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(BINARY_SENSOR_PATH))
    entity_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "EltakoYamlBinarySensor"
    )
    handler = next(
        node for node in entity_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_handle_telegram"
    )
    # Execute the production handler without importing Home Assistant.
    stub_class = ast.ClassDef(
        name="SensorUnderTest",
        bases=[],
        keywords=[],
        body=[handler],
        decorator_list=[],
    )
    context = {
        "_is_f4usm61b_device": lambda device: device.get("device_type") == "F4USM61B",
        "_f4usm61b_mode": lambda device: device["operating_mode"],
        "_is_ffg7b_device": lambda device: False,
        "_LOGGER": logging.getLogger(__name__),
    }
    exec(
        compile(
            ast.fix_missing_locations(ast.Module(body=[stub_class], type_ignores=[])),
            str(BINARY_SENSOR_PATH),
            "exec",
        ),
        context,
    )
    return context["SensorUnderTest"]


class F4USM61BMode6MotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sensor_class = _load_telegram_handler()

    def make_sensor(self, mode):
        sensor = self.sensor_class()
        sensor.device_config = {
            "id": "FF-AA-BB-CC",
            "device_type": "F4USM61B",
            "operating_mode": mode,
        }
        sensor.key = "movement"
        sensor._inverted = False
        sensor._state = None
        sensor.updated = 0

        def update():
            sensor.updated += 1

        sensor.schedule_update_ha_state = update
        return sensor

    def send(self, sensor, raw):
        sensor._handle_telegram(
            SimpleNamespace(
                sender_id="FF-AA-BB-CC",
                decoded={"movement": raw == 0x0D, "motion_raw": raw},
            )
        )

    def test_motion_status_is_not_inverted_twice(self):
        for mode in (3, 6):
            with self.subTest(mode=mode):
                sensor = self.make_sensor(mode)
                self.send(sensor, 0x0D)
                self.assertIs(sensor._state, True)
                self.assertEqual(sensor.updated, 1)
                self.send(sensor, 0x0F)
                self.assertIs(sensor._state, False)
                self.assertEqual(sensor.updated, 2)

    def test_unsupported_values_do_not_change_state(self):
        sensor = self.make_sensor(6)
        self.send(sensor, 0x0D)
        self.send(sensor, 0x08)
        self.assertIs(sensor._state, True)
        self.assertEqual(sensor.updated, 1)

    def test_other_sender_does_not_change_state(self):
        sensor = self.make_sensor(6)
        sensor._handle_telegram(
            SimpleNamespace(
                sender_id="11-22-33-44",
                decoded={"movement": True, "motion_raw": 0x0D},
            )
        )
        self.assertIsNone(sensor._state)
        self.assertEqual(sensor.updated, 0)


if __name__ == "__main__":
    unittest.main()
