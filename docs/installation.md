# Installation und Updates

[← Dokumentationsübersicht](README.md)

## Voraussetzungen

- Home Assistant **2026.11.0 oder neuer** für v0.1.172.
- Ein kompatibles Gateway, z. B. **FAM-USB** oder **FGW14-USB**; siehe [Gateways](gateways.md).
- Schreibzugriff auf die Home-Assistant-Konfiguration für die manuelle Installation.
- Für die komfortable Geräteeinrichtung empfiehlt sich [EEDTOY](eedtoy.md).

**Vor Installation und Updates ein vollständiges Home-Assistant-Backup erstellen.**

## Installation über den Home Assistant Marketplace

1. In Home Assistant den **Marketplace** öffnen.
2. Nach **ELTAKO Sensors & Actuators** suchen und die Integration installieren.
3. Alternativ die Funktion **Add from link / Aus Link hinzufügen** mit der URL
   `https://github.com/DenisZirn/eltako-sensors-actuators` verwenden.
4. **Bei der Erstinstallation ist kein Neustart erforderlich.** Die Integration ist direkt nach dem Marketplace-Download verfügbar.
5. **Einstellungen → Geräte & Dienste → Integration hinzufügen → ELTAKO Sensors & Actuators** öffnen, USB-Port auswählen und die Einrichtung abschließen.

Die [öffentliche Katalogaufnahme](https://github.com/hacs/default/pull/13465) wurde am 19.11.2026 angenommen.

## Manuelle Installation

1. Das [manuelle Installationspaket `eltako_sensors_actuators_v0.1.172.zip`](https://github.com/DenisZirn/eltako-sensors-actuators/releases/download/v0.1.172/eltako_sensors_actuators_v0.1.172.zip) herunterladen.
2. Archiv entpacken und den enthaltenen Ordner `eltako_sensors_actuators` nach
   `/config/custom_components/` kopieren.
3. Kontrollieren, dass die Dateien direkt an dieser Stelle liegen:

   ```text
   /config/custom_components/eltako_sensors_actuators/
     __init__.py
     manifest.json
     gateway.py
     bus/
     ...
   ```

   **Keinen zusätzlichen verschachtelten Ordner** beim Entpacken erzeugen.
4. Home Assistant vollständig neu starten.
5. Die Integration unter **Geräte & Dienste** hinzufügen.

Das zusätzlich veröffentlichte `ELTAKO_Sensors_Actuators.zip` ist das Paket für Marketplace/HACS. Dort liegen die Integrationsdateien direkt an der Archivwurzel.

**FHK61-Hinweis für v0.1.172:** Die Temperatursteuerung bleibt enthalten und funktioniert im bestätigten Aufbau ohne eingelernte Betriebsart. Bitte beim FHK61 vorerst **keine Betriebsart einlernen**; dieser Teil wird separat weiter geprüft.

## Einrichtung nach der Installation

Die Integration zuerst mit dem passenden Gateway verbinden. Danach in den Integrationsoptionen **EEDTOY YAML importieren oder ersetzen** wählen; die YAML wird **nicht** als eigener Block in `configuration.yaml` eingetragen. Mehr dazu unter [EEDTOY/YAML](eedtoy.md).

Eine Config-Entry-Instanz entspricht einem physischen Gateway. Bei mehreren Gateways entsprechende Einträge anlegen und die zugehörigen YAML-Blöcke auswählen.

## Aktualisierungen und Neustart

- Bei einer **neuen Versionsnummer** kann der Marketplace ein Update anbieten.
- Nach dem Update einer bereits geladenen Integration oder einem manuellen Austausch der Integrationsdateien **Home Assistant neu starten**. Ein bloßes Neuladen der Integration ersetzt den Neustart bei einem Code-Update nicht.
- Ein erneuter EEDTOY-YAML-Import ist nach einem Update nicht erforderlich. Bestehende Geräte und Entitäten bleiben erhalten.
- **Besonderheit v0.1.165:** Die installierbare ZIP wurde nachträglich mit einem getesteten **F2L14-FAM-USB-Fix** ersetzt, **ohne neue Versionsnummer**. Bei schon installiertem v0.1.165 erscheint deswegen in der Regel **kein automatischer Update-Hinweis**. In diesem Fall die aktuelle ZIP erneut manuell installieren.
- YAML-Import und Änderung des seriellen Anschlusses lösen nach erfolgreichem Speichern einen **gezielten Reload** des betroffenen Eintrags aus. Eine Änderung der Raumtemperaturquelle wird direkt übernommen. Auch bei einer Änderung des FHK14/F4HK14-Modus ist kein Home-Assistant-Neustart erforderlich. Bei Bedarf gibt es den Dienst `eltako_sensors_actuators.reload_config`.

| Vorgang | Neustart erforderlich? |
| --- | --- |
| Erstinstallation über Marketplace | Nein |
| Update einer bereits geladenen Integration | Ja |
| Manuelle Installation / Dateiaustausch | Ja |
| EEDTOY-YAML-Import, Gateway- oder FHK14/F4HK14-Modusänderung | Nein |
| Raumtemperatursensor zuweisen | Nein |

Siehe auch die [offiziellen Marketplace-Entwicklervorgaben zum Neustart](https://contributors.home-assistant.io/marketplace/guides/integrations/#restarts).

[USB-Gateways einrichten →](gateways.md)
