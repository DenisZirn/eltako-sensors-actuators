# ELTAKO Sensors & Actuators v0.1.171

Dieses Update verbessert die Kompatibilität mit bestehenden Installationen und älteren EEDTOY-Projekten.

## Verbesserungen

- **Sensoren:** Korrigierte Erkennung älterer Gerätekonfigurationen, insbesondere FTKE, FFTE, FFG7B, FTKB und FBHT.
- **FUTH:** Die Temperaturregelung und der Temperatursensor verwenden dieselbe Isttemperatur.
- **FTR:** Veraltete Frostschutzentitäten werden bei der Aktualisierung bereinigt.
- **Updates:** Verbesserter Schutz bestehender Entity-IDs und damit bestehender Automationen.

## Hinweise

Die FSM60B-Batteriewarnung aus v0.1.170 bleibt unverändert. Beim FHK61 bitte weiterhin keine Betriebsart einlernen.

Die automatisierten Regressionstests und die praktischen Tests der verfügbaren Geräte bilden die Freigabegrundlage. Weitere Hardwaretests (FAH, FWS81, FCO2TF65 und weitere Betriebsarten des F4USM61B) stehen noch aus.

## Installation

Vor dem Update ein Home-Assistant-Backup erstellen. Über Marketplace/HACS oder das manuelle ZIP-Paket aktualisieren und Home Assistant neu starten. Ein erneuter YAML-Import ist nicht erforderlich.
