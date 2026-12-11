"""Temporary, read-only API probe (round 5); results are logged once per start.

Round 5 asks the undocumented "Device" object (every device on the site:
thermostats, the zone controller, the gateway) for network health fields
such as signal strength, battery and last contact. Remove once answered.
"""

from __future__ import annotations

DEVICE_FIELDS = [
    "name", "serialNo", "type", "deviceType", "model", "modelNo", "version", "firmware", "gateway",
    "status", "statusDisplay", "online", "connected", "lastContact", "lastSeen", "lastUpdate",
    "lastCommunication", "lastCheckIn", "signal", "signalStrength", "rssi", "lqi", "linkQuality",
    "battery", "batteryLevel", "parent", "route", "hops", "nodeName", "node", "macAddress",
    "installDate", "description", "groupName", "zoneController", "network", "uptime", "temperature",
]


def build_probes() -> list[tuple[str, dict[str, str]]]:
    """(label, query params); params never include credentials."""
    return [("Device, network health fields", {"object": "Device", "value": ";".join(DEVICE_FIELDS) + ";"})]
