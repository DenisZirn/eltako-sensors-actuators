"""Presentation-only localization for runtime labels and error messages.

Protocol values, user-supplied names, registry keys and stored options are
never translated. Home Assistant's native catalogs handle static UI strings.
"""
from __future__ import annotations

import re

_LABELS = {
    "Letztes Telegramm": "Last message",
    "Isttemperatur": "Current temperature",
    "Temperatur": "Temperature",
    "Solltemperatur": "Target temperature",
    "Betriebsart": "Operating mode",
    "Nachtabsenkung": "Night setback",
    "Luftfeuchtigkeit": "Humidity",
    "Frostschutz": "Frost protection",
    "Heizanforderung": "Heating demand",
    "Sommerbetrieb": "Summer mode",
    "Lerntelegramm senden": "Send teach-in telegram",
    "Funk-Lerntelegramm senden": "Send radio teach-in telegram",
    "Temperaturregler einlernen": "Teach in temperature controller",
    "Betriebsart einlernen": "Teach in operating mode",
    "PWM-Stellwert": "PWM output",
    "Priorität": "Priority",
    "Relais": "Relay",
    "Rauchalarm": "Smoke alarm",
    "Rauchstatus": "Smoke status",
    "Batterie niedrig": "Low battery",
    "Wasseralarm": "Water alarm",
    "Schaltzustand": "Switch state",
    "Bewegung": "Motion",
    "Fenster": "Window",
    "Belegung": "Occupancy",
    "Fenster offen": "Window open",
    "Kontakt offen": "Contact open",
    "Näherung": "Proximity",
    "Regen": "Rain",
    "Ventil blockiert": "Valve obstructed",
    "Temperaturfehler": "Temperature sensor fault",
    "Taster gedrückt": "Button pressed",
    "Taste oben": "Top button",
    "Taste unten": "Bottom button",
    "Taste oben links": "Top left",
    "Taste oben rechts": "Top right",
    "Taste unten links": "Bottom left",
    "Taste unten rechts": "Bottom right",
    "Gedrueckte Taste": "Pressed button",
    "Tastenposition": "Button position",
    "Signalcode": "Signal code",
    "Daemmerung": "Dawn",
    "Helligkeit": "Brightness",
    "Helligkeit West": "Brightness west",
    "Helligkeit Sued": "Brightness south",
    "Helligkeit Ost": "Brightness east",
    "Windgeschwindigkeit": "Wind speed",
    "Zaehlerstand": "Energy total",
    "Aktuelle Leistung": "Current power",
    "Bewegungserkennung": "Movement detection",
    "Batteriespannung": "Battery voltage",
    "Spannung": "Voltage",
    "Solltemperaturvorgabe": "Target temperature command",
    "Ventilvorgabe": "Valve position command",
    "Raumtemperaturvorgabe": "Room temperature command",
    "Steuerdaten Rohwert": "Raw control data",
    "Fensterzustand": "Window state",
    "Ventilstellung": "Valve position",
    "EnOcean-ID": "EnOcean ID",
    "Manuell eingeben / Netzwerkpfad": "Enter manually / network path",
}
# Specific error prefixes/sentences. Dynamic gateway details stay verbatim.
_ERRORS = {
    "ELTAKO Gateway konnte nicht neu verbunden werden:": "ELTAKO gateway could not reconnect:",
    "ELTAKO Lern-/Anlerntelegramm konnte nicht gesendet werden:": "ELTAKO teach-in telegram could not be sent:",
    "ELTAKO FRGBW-Freiprofil-Lerntelegramm konnte nicht gesendet werden:": "ELTAKO FRGBW free-profile teach-in telegram could not be sent:",
    "Nicht unterstuetzter HVAC-Modus:": "Unsupported HVAC mode:",
    "Nicht unterstuetzte ELTAKO-Betriebsart:": "Unsupported ELTAKO operating mode:",
    "ELTAKO Klima-Telegramm konnte nicht gesendet werden:": "ELTAKO climate telegram could not be sent:",
    "ELTAKO Betriebsart-Telegramm konnte nicht gesendet werden:": "ELTAKO operating mode telegram could not be sent:",
    "Keine gueltige Zieltemperatur uebergeben": "No valid target temperature supplied",
    "Externe Raumtemperatur nicht verfügbar; Temperaturtelegramm nicht gesendet.": "External room temperature unavailable; temperature telegram was not sent.",
    "ELTAKO Temperatur-Telegramm konnte nicht gesendet werden:": "ELTAKO temperature telegram could not be sent:",
    "konnte nicht gesendet werden:": "could not be sent:",
    "Ungültige Rollladenposition": "Invalid cover position",
    "ELTAKO-Telegramm konnte nicht gesendet werden.": "ELTAKO telegram could not be sent.",
    "Prüfe Gateway-Port,": "Check the gateway port,",
    "Pruefe Gateway-Port,": "Check the gateway port,",
    "sender.id/sender.eep im YAML und ob der Aktor die Sender-ID angelernt hat.": "sender.id/sender.eep in the YAML, and whether the actuator has learned the sender ID.",
    "Technischer Fehler:": "Technical error:",
    "PWM-Stellwert muss zwischen 0 und 100 % liegen": "PWM output must be between 0 and 100%",
    "ELTAKO FHK61SSR PWM konnte nicht übertragen werden:": "ELTAKO FHK61SSR PWM could not be transmitted:",
    "Ungültige Heizungspriorität": "Invalid heating priority",
    "Priorität ist für diese Gerätekonfiguration nicht verfügbar": "Priority is not available for this device configuration",
    "Übertragung fehlgeschlagen": "Transmission failed",
    "unbekannter Fehler": "unknown error",
    "FUTH-Priorität konnte nicht gesendet werden": "FUTH priority could not be sent",
    "ELTAKO Schreibfunktion ist fuer diesen Schaltaktor noch nicht implementiert. Die Entitaet wurde aus dem YAML angelegt, aber das Senden von Telegrammen wird im naechsten Schritt hardwareseitig validiert.": "ELTAKO write support is not implemented for this actuator. The entity was created from YAML, but telegram transmission still requires hardware validation.",
}


def is_german(context) -> bool:
    """Resolve the installation language (German fallback for legacy callers)."""
    hass = getattr(context, "hass", context)
    language = getattr(getattr(hass, "config", None), "language", None)
    return not isinstance(language, str) or language.lower().startswith("de")


def display_label(context, label: str) -> str:
    """Translate only explicitly generated labels, not arbitrary name substrings."""
    if is_german(context):
        return label
    if label in _LABELS:
        return _LABELS[label]
    if re.fullmatch(r"Eingang E\d+", label):
        return label.replace("Eingang ", "Input ", 1)
    if label.startswith("Gateway "):
        return re.sub(r"(?<=\d) Gerät(e)?$", lambda m: " devices" if m[1] else " device", label)
    return label


def localized_error(context, message: str) -> str:
    """Localize known UI error phrases; keep underlying diagnostic detail."""
    if is_german(context):
        return message
    for original, translated in _ERRORS.items():
        message = message.replace(original, translated)
    return message


def gateway_label(context, label: str) -> str:
    """Gateway diagnostics originally used English, independently of HA."""
    if not is_german(context):
        return label
    names = {
        "Id": "ID",
        "Base Id": "Basis-ID",
        "USB Serial": "USB-Seriennummer",
        "USB Interface": "USB-Schnittstelle",
        "USB Protocol": "USB-Protokoll",
        "Message Delay": "Telegrammverzögerung",
        "Last Message Received": "Letztes empfangenes Telegramm",
    }
    if label.startswith("Reconnect Gateway"):
        return label.replace("Reconnect Gateway", "Gateway neu verbinden", 1)
    return names.get(label, label)
