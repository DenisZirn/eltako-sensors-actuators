"""Regression checks for the FUTH controller receive-side teach-in.

The FUTH's own A5-10-06 sensor learn telegram (40-30-0D-87) is
not the controller learn telegram it accepts under Learn > Controller.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
import unittest
from typing import Any


GATEWAY_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "eltako_sensors_actuators"
    / "gateway.py"
)


def _load_builder():
    source = GATEWAY_PATH.read_text(encoding="utf-8")
    syntax_tree = ast.parse(source, filename=str(GATEWAY_PATH))
    function = next(
        node
        for node in syntax_tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_build_teach_in_message"
    )
    def _no(*args, **kwargs):
        return False

    ctx = {
        "Any": Any,
        "_get_sender_id": lambda device: device.get("sender_id"),
        "_get_sender_eep": lambda device: device.get("sender_eep"),
        "_effective_sender_id_for_gateway": lambda sender, *_args, **_kwargs: sender,
        "parse_address": lambda sender: bytes.fromhex(sender.replace("-", "")),
        "format_address": lambda sender: "-".join(f"{part:02X}" for part in sender),
        "_device_name_upper": lambda device: str(device.get("name", "")).upper(),
        "_is_rgbw_device_config": _no,
        "_is_cover_direct_command_device": _no,
        "_is_fsud_230v": _no,
        "_is_fhk_pwm_device": _no,
        "_is_func38_dimmer_device": _no,
        "_is_func38_switch_device": _no,
        "_is_futh55ed_device": _no,
        "is_fhk61_230v_temperature_profile": _no,
        "GATEWAY_TYPE_FAM_USB": "fam-usb",
        "TEACH_IN_A5_10_06_HEATING_COOLING": bytes.fromhex("40300D87"),
        "build_regular_4bs": lambda address, data, status, outgoing: {
            "address": address,
            "data": bytes(data),
            "status": status,
            "outgoing": outgoing,
        },
        "_LOGGER": logging.getLogger(__name__),
        "UnsupportedEltakoCommand": RuntimeError,
    }
    module = ast.Module(body=[function], type_ignores=[])
    exec(compile(ast.fix_missing_locations(module), str(GATEWAY_PATH), "exec"), ctx)
    return ctx["_build_teach_in_message"]


class FUTHControllerTeachInTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.builder = staticmethod(_load_builder())

    def build(self, model):
        return self.builder(
            {
                "device_type": model,
                "name": model,
                "platform": "climate",
                "eep": "A5-10-06",
                "sender_eep": "A5-10-06",
                "sender_id": "FF-A6-04-81",
            },
            gateway_type="fam-usb",
            gateway_base_id="FF-A6-04-80",
        )[0]

    def test_futh_controller_learn_payload(self):
        for model in ("FUTH55", "FUTH55ED", "FUTH65D"):
            with self.subTest(model=model):
                frame = self.build(model)
                self.assertEqual(frame["data"], bytes.fromhex("40300D85"))
                self.assertEqual(frame["status"], 0x80)
                self.assertEqual(frame["address"], bytes.fromhex("FFA60481"))

    def test_fhk_actor_learning_unchanged(self):
        for model in ("FHK14", "F4HK14", "FAE14"):
            with self.subTest(model=model):
                self.assertEqual(
                    self.build(model)["data"], bytes.fromhex("40300D87")
                )


if __name__ == "__main__":
    unittest.main()
