"""Temporary, read-only API probes (round 4); results are logged once per start.

Round 4 looks for the zone accessories as objects of their own (the TA1 duct
sensor and damper wiring, which are wired to their thermostat), tries the
damper configuration names from Pelican's zone damper manual as thermostat
attributes, and summarises yesterday's damper offset and discharge
temperature against each zone's run status. Every probe is a GET. Remove once
answered.
"""

from __future__ import annotations

from datetime import datetime, timedelta

FMT = "%Y-%m-%dT%H:%M"

ACCESSORY_OBJECTS = [
    "Slave", "Slaves", "RemoteSensor", "Sensor", "TA1", "Accessory", "PEARL", "Damper",
    "DamperController", "WiredSensor", "Device", "ThermostatSlave",
]
ACCESSORY_VALUE = "name;serialNo;type;value;temperature;thermostat;status;"

DAMPER_CONFIG = [
    "name", "damperType", "actuatorTravelTime", "travelTime", "ventilationDamperPosition",
    "maxDamperPosition", "maximumDamperPosition", "minDamperPosition", "damperPosition",
    "damperSignalOutput", "damperActuatorVoltages", "damperOpenVoltage", "damperClosedVoltage",
    "dumpZone", "fanControl", "cyclesPerHour", "tempSensor", "wiredSensor", "wiredSensorFunction",
    "sensorFunction", "inputSensor", "satisfyCoolingWithAggressive", "capacityManagement",
    "reheatType", "reheat", "damperOutput", "damperState", "relayOutputs", "outputs", "wiringModule",
    "remoteSensors", "averaging", "sensorAveraging", "demand", "demandLevel", "heatingDemand",
    "coolingDemand", "ventilationDemand", "zoneDemand", "cycle", "activeCycle",
]


def _window(now: datetime) -> str:
    day = (now - timedelta(days=1)).replace(second=0, microsecond=0)
    return (
        f"startDateTime:{day.replace(hour=6, minute=0).strftime(FMT)};"
        f"endDateTime:{day.replace(hour=22, minute=0).strftime(FMT)};"
    )


def build_probes(zone_serial: str | None) -> list[tuple[str, dict[str, str]]]:
    """(label, query params) for the field-by-field probes; params never include credentials."""
    one = f"serialNo:{zone_serial};" if zone_serial else ""
    probes = [(f"object={o}", {"object": o, "value": ACCESSORY_VALUE}) for o in ACCESSORY_OBJECTS]
    probes.append(("Thermostat, damper manual config names", {"object": "Thermostat", "selection": one,
                                                             "value": ";".join(DAMPER_CONFIG) + ";"}))
    return probes


def remote_history_probe(now: datetime, serial: str) -> dict[str, str]:
    """Yesterday 06:00-22:00: run status and remote device values for one thermostat."""
    return {
        "object": "ThermostatHistory",
        "selection": f"serialNo:{serial};" + _window(now),
        "value": "name;timestamp;runStatus;slaves;",
    }
