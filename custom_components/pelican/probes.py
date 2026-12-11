"""Temporary, read-only API probes (round 3); results are logged once per start.

Round 3 checks whether thermostat occupancy changed during yesterday's working
hours (setting vs sensor), looks for built-in API help, and tries history,
usage and further fields for the zone controller. Every probe is a GET.
Remove once answered.
"""

from __future__ import annotations

from datetime import datetime, timedelta

FMT = "%Y-%m-%dT%H:%M"

HISTORY_FIELDS = ["status", "setBy", "runStatus", "system", "heatSetting"]
HISTORY_VALUE = "name;timestamp;status;setBy;runStatus;system;heatSetting;temperature;"

ZC_MORE = [
    "status", "occupancy", "schedule", "setBy", "temperature", "heatSetting", "coolSetting", "system",
    "fan", "weight", "averaging", "averageTemperature", "votes", "priority", "minRuntime", "minOffTime",
    "stageDelay", "stageUpTime", "stageDownTime", "changeoverDelay", "maxSupplyTemp", "minSupplyTemp",
    "staticPressureSetting", "targetPressure", "bypass", "economizerMode", "economizerSetpoint",
    "freeCooling", "outsideAirMin", "minPosition", "mixedAirSetpoint",
]

TSTAT_MORE = [
    "name", "damperPosition", "damperMax", "damperMin", "damperStatus", "maxDamper", "minDamper",
    "airflow", "cfm", "maxAirflow", "minAirflow", "occupancySensor", "occupied", "occupancyStatus",
    "motion", "vacancy", "occupiedHeatSetting", "occupiedCoolSetting", "vacantHeatSetting",
    "vacantCoolSetting", "zonePriority", "zoneWeight", "zoneName", "zoneNumber",
]


def _v(attrs: list[str]) -> str:
    return ";".join(attrs) + ";"


def yesterday_window(now: datetime) -> str:
    """06:00 to 22:00 local time yesterday, as a Pelican selection."""
    day = (now - timedelta(days=1)).replace(second=0, microsecond=0)
    return (
        f"startDateTime:{day.replace(hour=6, minute=0).strftime(FMT)};"
        f"endDateTime:{day.replace(hour=22, minute=0).strftime(FMT)};"
    )


def build_probes(now: datetime, zone_serial: str | None) -> list[tuple[str, dict[str, str]]]:
    """(label, query params) for the field-by-field probes; params never include credentials."""
    window = yesterday_window(now)
    one = f"serialNo:{zone_serial};" if zone_serial else ""
    return [
        ("help: request=help", {"request": "help"}),
        ("help: object=Help", {"object": "Help"}),
        ("help: Thermostat value=help", {"object": "Thermostat", "selection": one, "value": "help;"}),
        ("help: request=describe", {"request": "describe", "object": "Thermostat"}),
        ("help: request=list", {"request": "list"}),
        ("ZoneController, more fields", {"object": "ZoneController", "value": _v(ZC_MORE)}),
        ("Thermostat, damper/occupancy fields", {"object": "Thermostat", "selection": one, "value": _v(TSTAT_MORE)}),
        (
            "ZoneControllerHistory, yesterday",
            {"object": "ZoneControllerHistory", "selection": window, "value": "name;timestamp;runStatus;slaves;zones;"},
        ),
        (
            "ThermostatUsage, 2nd-floor zone, yesterday by hour",
            {
                "object": "ThermostatUsage",
                "selection": one + window + "duration:hour;",
                "value": "name;timestamp;heatMinutes;coolMinutes;fanMinutes;heatStage2Minutes;coolStage2Minutes;",
            },
        ),
    ]


def history_probe(now: datetime, serial: str) -> dict[str, str]:
    """Yesterday's working-hours history for one thermostat."""
    return {
        "object": "ThermostatHistory",
        "selection": f"serialNo:{serial};" + yesterday_window(now),
        "value": HISTORY_VALUE,
    }
