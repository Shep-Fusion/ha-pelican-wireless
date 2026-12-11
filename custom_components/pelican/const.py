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

# Further documented Thermostat attributes, read on every poll for the
# system-information sensors. If Pelican refuses this longer request, the
# integration falls back to READ_ATTRS alone.
EXTRA_ATTRS = [
    "groupName",
    "modelNo",
    "version",
    "gateway",
    "installDate",
    "description",
    "auxStatus",
    "slaves",
    "co2Level",
    "co2Setting",
    "humidifySetting",
    "dehumidifySetting",
    "humidityControl",
    "outsideVentilation",
    "setback",
    "scheduleName",
    "scheduleRepeat",
    "systemType",
    "heatStages",
    "coolStages",
    "fanStages",
    "HeatNeedsFan",
    "auxHeat",
    "reversingValve",
    "cycleRate",
    "anticipationDegrees",
    "calibrationOffset",
    "fanCirculationTime",
    "temperatureFormat",
    "minHeatSetting",
    "maxHeatSetting",
    "minCoolSetting",
    "maxCoolSetting",
    "allowKeypadDisable",
    "weight",
    "heatingType",
    "heating2Type",
    "heatingAuxType",
    "coolingType",
    "cooling2Type",
    "minSafeHumidity",
    "maxSafeHumidity",
    "minSafeTemp",
    "maxSafeTemp",
    "notificationSensitivity",
    "notificationSetpoint",
    "notificationUnreachable",
]
