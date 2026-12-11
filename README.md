# Pelican Wireless for Home Assistant

Unofficial custom integration for Pelican Wireless thermostats, using Pelican's cloud API (`https://<site>.officeclimatecontrol.net/api.cgi`).

- One climate entity per thermostat: temperature, humidity, heat/cool setpoints, mode (Off/Heat/Cool/Auto), fan (Auto/On), running state. The setpoint controls follow the limits set in Pelican (e.g. a heat maximum of 72°F).
- Per thermostat: a **Keypad** lock (lock/unlock the thermostat's front keypad), **Run status** in words (e.g. "Heating – high (stage 2)"), **Set by** and **Occupancy** sensors, a **CO2** sensor where the thermostat reports one, a **Damper Offset** sensor, **Damper** open/closed indicator and **Damper status** in words (closed, open for ventilation, open for heating/cooling) for zoned systems, a **Discharge air** temperature where the zone has a duct sensor, a **Waiting** sensor for zones served by a zone controller, and a diagnostic **System** sensor whose attributes hold the equipment and configuration values Pelican returns.
- Per Pelican zone controller (the controller that runs a rooftop unit), a device with **Status** (Off, Fan only, Heating/Cooling low or high stage), **Supply air**, **Return air** and **Outside air** temperatures, **Supply-return difference**, **Static pressure** (in. w.c.), **Economizer** (% open), and counts of zones calling for heat, calling for cooling and waiting. Zone thermostats are linked to the unit that serves them. The zone controller object is not in Pelican's published API documentation, so this part may change if Pelican changes it.
- Every device on the site (thermostats, zone controllers, wireless repeaters, gateway) gets a diagnostic **Last restart** time from Pelican's device list; repeaters and the gateway appear as devices of their own.
- Polls every 2 minutes (the device list every 10 minutes). After a change, made from Home Assistant, the Pelican app or a thermostat (not by the schedule), it refreshes straight away and polls every minute for the next 30 minutes.
- Services for schedules (see below), so Home Assistant can manage the schedules that Pelican itself runs.
- Credentials are entered in the Home Assistant setup form and stored only in your Home Assistant instance.

## Install (HACS)
HACS → ⋮ → Custom repositories → add this repo URL, type **Integration** → Download → restart Home Assistant → Settings → Devices & services → Add integration → **Pelican Wireless**.

## Schedules

Pelican keeps running its own schedules even when Home Assistant or the internet is down, so the integration lets Home Assistant *write* those schedules rather than replace them.

- `pelican.get_schedule` returns each thermostat's own recurring schedule, plus which schedule the thermostat is using (`schedule`, `scheduleName`, `scheduleRepeat`).
- `pelican.set_schedule` (administrators only) writes set times to each thermostat's own schedule, then reads the schedule back and reports `verified` and any `problems`. Days you don't list are left unchanged. It defaults to a **dry run** that only shows the operations it would send; set `dry_run: false` to write. `activate: true` switches the thermostat from a shared schedule to its own schedule, and `repeat` sets Daily, Weekday or Weekly.
- `pelican.api_get` (administrators only) is a read-only request to the Pelican API, for diagnostics.

```yaml
action: pelican.set_schedule
data:
  entity_id: climate.front_office
  dry_run: true
  repeat: Weekly
  schedule:
    weekdays:
      - {time: "07:30", system: Auto, heat: 68, cool: 76}
      - {time: "17:00", system: "Off"}
    weekend:
      - {time: "00:00", system: "Off"}
response_variable: result
```

Pelican's documentation for the schedule objects is incomplete, so check the response of a dry run, and then of a write to a single thermostat, before relying on it.

