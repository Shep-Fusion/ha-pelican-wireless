"""Constants for the Pelican Wireless integration."""

DOMAIN = "pelican"

CONF_SITE = "site"  # e.g. "mysite" -> https://mysite.officeclimatecontrol.net

SCAN_INTERVAL_SECONDS = 120
# After a change (from Home Assistant, the Pelican app or a thermostat), poll faster for a while.
BOOST_INTERVAL_SECONDS = 60
BOOST_SECONDS = 30 * 60
# Settings whose change (not by the schedule) starts the faster polling.
WATCHED_SETTINGS = ("system", "heatSetting", "coolSetting", "fan", "frontKeypad")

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
    "zoneController",
    "nodeName",
    "waitingStatus",
    "demandRequest",
    "demandControl",
    "damperType",
    "fanControl",
    "reheatType",
]

# Polls in a row with a login error before Home Assistant asks for the password again.
AUTH_FAILURES_BEFORE_REAUTH = 2

# Polls in a row on which Pelican refuses the full attribute list before the basic list is used
# for a while, and how long before the full list is tried again.
EXTENDED_REFUSALS_BEFORE_BASIC = 3
BASIC_ATTRS_RETRY_SECONDS = 30 * 60

# Failed zone controller polls in a row before its last values are dropped
# (its entities then show as unavailable instead of stale).
CONTROLLER_STALE_POLLS = 3

# Attributes read on every poll for each zone controller (the undocumented
# "ZoneController" object: the Pelican controller that runs a rooftop unit).
CONTROLLER_ATTRS = [
    "name",
    "description",
    "serialNo",
    "runStatus",
    "statusDisplay",
    "economizer",
    "systemType",
    "heatStages",
    "coolStages",
    "fanStages",
    "auxHeat",
    "heatNeedsFan",
    "reversingValve",
    "version",
    "gateway",
    "installDate",
    "zones",
    "slaves",
]

# Attributes read for every device on the site (the undocumented "Device" object).
DEVICE_ATTRS = ["name", "serialNo", "deviceType", "modelNo", "version", "gateway", "nodeName", "uptime"]
DEVICE_REFRESH_SECONDS = 600

# Economizer actuator signal range (volts) used for "% open".
ECONOMIZER_MIN_V = 2.0
ECONOMIZER_MAX_V = 10.0


# ThermostatEvent fields (one-time events that override the recurring schedule).
EVENT_ATTRS = [
    "name",
    "serialNo",
    "eventId",
    "title",
    "startDate",
    "startTime",
    "endTime",
    "system",
    "heatSetting",
    "coolSetting",
    "fan",
    "keypad",
    "origin",
    "editable",
]
DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]

# Schedule groups (set up under the integration's Configure button).
CONF_GROUPS = "groups"
CONF_FALLBACK = "fallback_schedule"
CONF_WEB = "web_details"  # read extra details from the Pelican website (optional)
WEB_OUTPUTS_SECONDS = 300  # rooftop unit outputs from the website
WEB_SCHEDULES_SECONDS = 1800  # schedules and holidays from the website
CONF_IPAWS = "public_alerts"  # read FEMA's open IPAWS alert feed (optional)
CONF_IPAWS_CODES = "public_alert_counties"  # SAME county codes, e.g. "048201"
CONF_IPAWS_TEST = "public_alert_test_feed"  # use FEMA's test feed instead of the live one
IPAWS_POLL_SECONDS = 120  # FEMA asks for no more than one request every two minutes
EVENT_PUBLIC_ALERT = "pelican_public_alert"
# A tracked alert cancelled by its issuer, or updated so it no longer covers the area.
EVENT_PUBLIC_ALERT_ENDED = "pelican_public_alert_ended"
PELICAN_SCHEDULE_PREFIX = "HA "  # Pelican shared schedule for a group: "HA <group name>"
GROUP_CHECK_MINUTES = 10  # how often to look for schedule helper edits (cheap: local reads only)
SYSTEM_CHOICES = ["Auto", "Heat", "Cool", "Off"]
FAN_CHOICES = ["Auto", "On"]

# Override all.
KEYPAD_CHOICES = ["Unchanged", "Locked", "Unlocked"]
