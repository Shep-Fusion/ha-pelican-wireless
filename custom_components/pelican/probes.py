"""Temporary, read-only API probes to discover what Pelican exposes beyond thermostats.

Round 2. Round 1 found that the undocumented object=ZoneController answers (the
controller that runs the rooftop unit), that thermostats report a zoneController
attribute, and that the history/usage/site objects need an explicit value list.
Every probe is a GET; results are logged once per start. Remove once answered.
"""

from __future__ import annotations

from datetime import datetime, timedelta

ZC_KNOWN = [
    "name", "description", "serialNo", "runStatus", "statusDisplay", "economizer",
    "systemType", "heatStages", "coolStages", "fanStages", "auxHeat", "heatNeedsFan",
    "reversingValve", "version", "gateway", "installDate", "zones", "slaves",
]

# Second-round guesses for the relay and analog outputs the portal shows.
ZC_GUESSES = [
    "relayStatus", "relayOutputs", "relayState", "outputStatus", "outputState", "analogOutputs",
    "analogInputs", "inputs", "sensors", "fanOutput", "fanSignal", "fanSpeedOutput", "vfd",
    "vfdOutput", "variableFanSpeed", "economizerOutput", "economizerSignal", "staticPressureSetting",
    "targetStatic", "targetOperatingStatic", "heatStage", "coolStage", "stageStatus", "activeStage",
    "heatDemand", "coolDemand", "zoneRequests", "lockout", "fault", "faults", "alarm", "alarms",
    "occupancy", "schedule", "setback", "demandControl", "demandRequest", "demandAllow",
    "minFanSpeed", "bypassController", "staticPressure", "highLimit", "minDamperPosition",
]

TSTAT_LINKS = ["name", "serialNo", "nodeName", "zoneController", "waitingStatus", "demandRequest", "demandControl"]


def _v(attrs: list[str]) -> str:
    return ";".join(attrs) + ";"


def build_probes(now: datetime, serial: str | None = None) -> list[tuple[str, dict[str, str]]]:
    """(label, query params) for each probe; params never include credentials."""
    fmt = "%Y-%m-%dT%H:%M"
    window = f"startDateTime:{(now - timedelta(hours=1)).strftime(fmt)};endDateTime:{now.strftime(fmt)};"
    day = f"startDateTime:{(now - timedelta(days=1)).strftime(fmt)};endDateTime:{now.strftime(fmt)};"
    one = f"serialNo:{serial};" if serial else ""
    probes: list[tuple[str, dict[str, str]]] = [
        ("ZoneController, all known fields", {"object": "ZoneController", "value": _v(ZC_KNOWN)}),
        ("ZoneController, round-2 guesses", {"object": "ZoneController", "value": _v(ZC_GUESSES)}),
        ("Thermostat, controller links", {"object": "Thermostat", "value": _v(TSTAT_LINKS)}),
        (
            "ThermostatHistory, 1 thermostat, last 1h",
            {
                "object": "ThermostatHistory",
                "selection": one + window,
                "value": "name;timestamp;temperature;heatSetting;coolSetting;runStatus;system;slaves;",
            },
        ),
        (
            "ThermostatUsage, 1 thermostat, last day",
            {
                "object": "ThermostatUsage",
                "selection": one + day + "duration:day;",
                "value": "name;timestamp;heatMinutes;coolMinutes;fanMinutes;heatStage2Minutes;CoolStage2Minutes;",
            },
        ),
        ("Site, non-identifying fields", {"object": "Site", "value": "type;timeZone;kwhCost;thermCost;OpenADRStatus;"}),
    ]
    return probes
