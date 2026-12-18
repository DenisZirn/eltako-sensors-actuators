# ELTAKO Sensors & Actuators v0.1.172

## Neu in dieser Version

- **FHK14 / F4HK14:** Heizen, Kühlen und Heizen/Kühlen werden entsprechend der am Aktor eingestellten Betriebsrichtung in Home Assistant unterstützt. HK ist die Voreinstellung; H und K können pro Kanal ausgewählt werden.
- **Klimaanzeige:** Der ausgeschaltete Zustand bleibt auch nach Temperatur-Rückmeldungen erhalten. Die Anzeige springt nicht mehr fälschlich auf Heizen.
- **Deutsch und Englisch:** Konfigurationsmenüs, Entitätsbeschriftungen, Einlernbuttons, Meldungen und die Funk-/Bus-Diagnose wurden sprachlich überarbeitet.
- **Kompatibilität:** Bestehende Entity-IDs, Unique-IDs und gespeicherte technische Zustandswerte bleiben bei der Aktualisierung erhalten.

Hinweis zur Sprache: Historische Zustandswerte (z. B. Heizungsprioritäten) werden aus Kompatibilitätsgründen nicht umbenannt; einige dieser Rohwerte bleiben daher auch in der englischen Oberfläche deutsch.

Die Betriebsrichtung in der Integration muss zur Einstellung am Aktor passen. Die Integration stellt den Hardware-Drehschalter nicht um. Beim FHK61 bitte weiterhin keine Betriebsart einlernen.

## English

- **FHK14 / F4HK14:** Heating, cooling and heating/cooling modes matching the physical actuator setting. HK is the default; H and K are selectable per channel.
- **Climate display:** Temperature feedback no longer incorrectly changes an OFF climate entity back to heating.
- **German and English:** Improved configuration menus, entity labels, teach-in buttons, notifications and radio/bus diagnostics.
- **Compatibility:** Existing entity IDs, unique IDs and stored technical state values are preserved on update.

For compatibility, legacy state values (e.g. heating priority options) are not renamed; some remain German in the English UI.

Match the integration setting to the physical actuator mode. Do not teach in the operating mode on FHK61 for now.

## Installation / Update

229 automatisierte Regressionstests bestanden; der kombinierte Beta-5-Stand wurde im Praxistest bestätigt.

Vor dem Update ein Backup erstellen. Über Marketplace/HACS oder das manuelle ZIP-Paket aktualisieren und Home Assistant neu starten. Ein erneuter YAML-Import ist nicht notwendig.

Before updating, create a backup. Update via Marketplace/HACS or the manual ZIP and restart Home Assistant. No YAML re-import is needed.
