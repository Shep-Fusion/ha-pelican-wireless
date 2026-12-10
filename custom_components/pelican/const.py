"""Constants for the Pelican Wireless integration."""

DOMAIN = "pelican"

CONF_SITE = "site"  # e.g. "mysite" -> https://mysite.officeclimatecontrol.net

SCAN_INTERVAL_SECONDS = 60

# Attributes read on every poll (Pelican "Thermostat" object).
READ_ATTRS = [
    "name",
    "serialNo",
    "temperature",
    "humidity",
    "heatSetting",
    "coolSetting",
    "system",
    "fan",
    "runStatus",
    "statusDisplay",
    "setBy",
    "status",
    "frontKeypad",
    "schedule",
]
