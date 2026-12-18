"""Verify the diagnostic panel's DE/EN UI and unmodified protocol data."""
from pathlib import Path
import shutil
import subprocess
import unittest

PANEL = (Path(__file__).resolve().parents[1] / "custom_components"
         / "eltako_sensors_actuators" / "frontend" / "diagnostics-panel.js")


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the frontend test")
class DiagnosticsLocalizationTests(unittest.TestCase):
    def test_ui_and_copied_logs_follow_ha_language(self):
        script = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
let Panel;
global.HTMLElement = class {};
global.customElements = {define: (_name, ctor) => {Panel = ctor;}};
vm.runInThisContext(fs.readFileSync(process.argv[1], "utf8"));
const panel = Object.create(Panel.prototype);
const nodes = new Map();
const get = id => {
  if (!nodes.has(id)) nodes.set(id, {
    value: "", options: [{value: ""}], addEventListener() {},
    replaceChildren(...opts) {this.options = opts;},
  });
  return nodes.get(id);
};
global.Option = class {constructor(text, value) {this.text = text; this.value = value;}};
panel.shadowRoot = {getElementById: get, innerHTML: ""};
Object.assign(panel, {
  _language: "en", _rendered: false, _timer: 1, _refreshMs: 500,
  _filter: "", _level: "", _gateway: "", _error: "",
  _events: [{timestamp:"2026-01-01", level:"info", type:"telegram_received",
             gateway:"fam-usb", decoded:{data_hex:"00-00-82-0F"}}],
});
const raw = JSON.stringify(panel._events[0]);
panel._renderShell();
panel._updateView();
assert.match(panel.shadowRoot.innerHTML, /Copy diagnostics/);
assert.match(get("summary").innerHTML, /0\.5 s/);
assert.match(panel._diagnosticsText(), /Entries: 1 of 1/);
assert.match(panel._diagnosticsText(), /telegram_received/);
assert.match(panel._diagnosticsText(), /00-00-82-0F/);
panel.hass = {locale:{language:"de-DE"}};
assert.match(panel.shadowRoot.innerHTML, /Diagnose kopieren/);
assert.match(get("summary").innerHTML, /0,5 s/);
assert.match(panel._diagnosticsText(), /Einträge: 1 von 1/);
panel.hass = {locale:{language:"fr"}};
assert.match(panel.shadowRoot.innerHTML, /Copy diagnostics/);
assert.equal(JSON.stringify(panel._events[0]), raw);
"""
        subprocess.run(["node", "-e", script, str(PANEL)], check=True,
                       capture_output=True, text=True)
