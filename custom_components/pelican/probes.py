"""Temporary, read-only API probes to discover what Pelican exposes beyond thermostats.

Every probe is a GET. Pelican documents only the Thermostat-family objects, but the
web portal shows a Zone Controller (the device that runs the rooftop unit), and an
open-source Pelican dashboard reads it through an undocumented 'ZoneController'
object. These probes try that object with known and guessed attribute names, plus
related object names, so the log shows which ones answer. Remove once answered.
"""

from __future__ import annotations

from datetime import datetime, timedelta

# Fields an open-source project requests from object=ZoneController.
ZC_KNOWN = [
    "name", "description", "serialNo", "runStatus", "statusDisplay", "economizer",
    "systemType", "heatStages", "coolStages", "fanStages", "auxHeat", "heatNeedsFan",
    "reversingValve", "zones", "slaves",
]

# Educated guesses, modelled on Thermostat attribute naming and the portal's labels.
ZC_GUESSES = [
    "nodeName", "modelNo", "version", "gateway", "installDate", "groupName", "status", "setBy",
    "temperature", "supplyTemperature", "returnTemperature", "outsideTemperature",
    "staticPressure", "pressure", "fanSpeed", "variableSpeedFan", "economizerPosition",
    "economizerDamper", "economizerState", "economizerFaults", "bypass", "bypassDamper",
    "relays", "outputs", "signals", "temperatures", "y", "y2", "y3", "w", "w2", "w3", "g", "g2",
    "an1", "an2", "an3", "an4", "a1", "a2", "s1", "s2", "t1", "t2", "t3",
    "request", "demand", "waitingStatus", "mode", "stage", "heatSetting", "coolSetting",
    "system", "fan", "frontKeypad", "outsideVentilation", "co2Level", "humidity",
]

# Thermostat-side attributes that may tie a zone to its controller or damper.
TSTAT_GUESSES = [
    "nodeName", "zoneController", "controller", "zone", "zoneName", "damper", "damperPosition",
    "damperOffset", "request", "waitingStatus", "demandRequest", "demandAllow", "demandControl",
    "supplyTemperature", "airflow", "cfm",
]


def _v(attrs: list[str]) -> str:
    return ";".join(attrs) + ";"


def build_probes(now: datetime) -> list[tuple[str, dict[str, str]]]:
    """(label, query params) for each probe; params never include credentials."""
    fmt = "%Y-%m-%dT%H:%M"
    window = f"startDateTime:{(now - timedelta(hours=2)).strftime(fmt)};endDateTime:{now.strftime(fmt)};"
    day = f"startDateTime:{(now - timedelta(days=1)).strftime(fmt)};endDateTime:{now.strftime(fmt)};"
    probes: list[tuple[str, dict[str, str]]] = [
        ("ZoneController, known fields", {"object": "ZoneController", "value": _v(ZC_KNOWN)}),
        ("ZoneController, guessed fields", {"object": "ZoneController", "value": _v(ZC_GUESSES)}),
        ("ZoneController, no value", {"object": "ZoneController"}),
        ("ZoneControllers, known fields", {"object": "ZoneControllers", "value": _v(ZC_KNOWN)}),
        ("ZoneCoordinator, known fields", {"object": "ZoneCoordinator", "value": _v(ZC_KNOWN)}),
        ("ZoneControllerHistory, last 2h", {"object": "ZoneControllerHistory", "selection": window}),
        ("ZoneControllerUsage, last day", {"object": "ZoneControllerUsage", "selection": day + "duration:day;"}),
        ("ZoneControllerSchedule", {"object": "ZoneControllerSchedule"}),
        ("Zone, no value", {"object": "Zone"}),
        ("Controller, no value", {"object": "Controller"}),
        ("Thermostat, link/damper guesses", {"object": "Thermostat", "value": _v(["name", *TSTAT_GUESSES])}),
        ("ThermostatHistory, last 2h", {"object": "ThermostatHistory", "selection": window}),
        ("ThermostatUsage, last day", {"object": "ThermostatUsage", "selection": day + "duration:day;"}),
        ("Site, no value", {"object": "Site"}),
        ("Notification, no value", {"object": "Notification"}),
        ("PowerOutput, no value", {"object": "PowerOutput"}),
    ]
    return probes
