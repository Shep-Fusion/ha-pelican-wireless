# Pelican Wireless for Home Assistant

Unofficial custom integration for Pelican Wireless thermostats, using Pelican's cloud API (`https://<site>.officeclimatecontrol.net/api.cgi`).

- One climate entity per thermostat: temperature, humidity, heat/cool setpoints, mode (Off/Heat/Cool/Auto), fan (Auto/On), running state. The setpoint controls follow the limits set in Pelican (e.g. a heat maximum of 72°F).
- Per thermostat: a **Keypad** lock (lock/unlock the thermostat's front keypad), **Run status** in words (e.g. "Heating – high (stage 2)"), **Set by** and **Occupancy** sensors, a **CO2** sensor where the thermostat reports one, a **Damper Offset** sensor, **Damper** open/closed indicator and **Damper status** in words (closed, open for ventilation, open for heating/cooling) for zoned systems, a **Discharge air** temperature where the zone has a duct sensor, a **Waiting** sensor for zones served by a zone controller, and a diagnostic **System** sensor whose attributes hold the equipment and configuration values Pelican returns.
- Per Pelican zone controller (the controller that runs a rooftop unit), a device with **Status** (Off, Fan only, Heating/Cooling low or high stage), **Supply air**, **Return air** and **Outside air** temperatures, **Supply-return difference**, **Static pressure** (in. w.c.), **Economizer** (% open), and counts of zones calling for heat, calling for cooling and waiting. Zone thermostats are linked to the unit that serves them. The zone controller object is not in Pelican's published API documentation, so this part may change if Pelican changes it.
- Every device on the site (thermostats, zone controllers, wireless repeaters, gateway) gets a diagnostic **Last restart** time from Pelican's device list; repeaters and the gateway appear as devices of their own.
- Polls every 2 minutes (the device list every 10 minutes). After a change, made from Home Assistant, the Pelican app or a thermostat (not by the schedule), it refreshes straight away and polls every minute for the next 30 minutes.
- Services for one-time events (see below), so Home Assistant can plan comfort periods that Pelican itself runs.
- Credentials are entered in the Home Assistant setup form and stored only in your Home Assistant instance.

## Install (HACS)
HACS → ⋮ → Custom repositories → add this repo URL, type **Integration** → Download → restart Home Assistant → Settings → Devices & services → Add integration → **Pelican Wireless**.

## Schedules and events

Pelican's API can write a thermostat's recurring schedule but cannot read it back, so Home Assistant manages comfort periods as **one-time events** instead. Pelican stores and runs events itself, even when Home Assistant or the internet is down, and they can be read back to check and deleted. Outside an event a thermostat follows its normal Pelican schedule, which stays as the fallback.

- `pelican.get_events` lists current and upcoming events, including ones made in the Pelican app.
- `pelican.set_event` (administrators only) creates an event on one or more thermostats (date, start, end, mode, heat/cool settings, fan, keypad), then reads Pelican's copy back and reports `verified` and any `problems`. Events can't cross midnight. Home Assistant's events get ids like `ha-<serial>-<yyyymmdd>-<hhmm>`, so sending the same event again updates it.
- `pelican.delete_event` (administrators only) deletes events by id, or Home Assistant's own events on given thermostats (optionally on one date). Events made in the Pelican app are only deleted by id.
- `pelican.api_get` (administrators only) is a read-only request to the Pelican API, for diagnostics.
- `pelican.api_set` (administrators only) is a raw set request, for testing features Pelican doesn't document. It changes real settings; every use is logged.

```yaml
action: pelican.set_event
data:
  entity_id: climate.front_office
  date: "2026-12-14"
  start: "07:45"
  end: "16:30"
  system: Auto
  heat: 68
  cool: 76
response_variable: result
```
