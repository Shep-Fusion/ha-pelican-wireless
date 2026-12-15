# Pelican Wireless for Home Assistant

Unofficial custom integration for Pelican Wireless thermostats, using Pelican's cloud API (`https://<site>.officeclimatecontrol.net/api.cgi`).

- One climate entity per thermostat: temperature, humidity, heat/cool setpoints, mode (Off/Heat/Cool/Auto), fan (Auto/On), running state. The setpoint controls follow the limits set in Pelican (e.g. a heat maximum of 72°F).
- Per thermostat: a **Keypad** lock (lock/unlock the thermostat's front keypad), **Run status** in words (e.g. "Heating – high (stage 2)"), **Set by** and **Occupancy** sensors, a **CO2** sensor where the thermostat reports one, a **Damper Offset** sensor, **Damper** open/closed indicator and **Damper status** in words (closed, open for ventilation, open for heating/cooling) for zoned systems, a **Discharge air** temperature where the zone has a duct sensor, a **Waiting** sensor for zones served by a zone controller, and a diagnostic **System** sensor whose attributes hold the equipment and configuration values Pelican returns.
- Per Pelican zone controller (the controller that runs a rooftop unit), a device with **Status** (Off, Fan only, Heating/Cooling low or high stage), **Supply air**, **Return air** and **Outside air** temperatures, **Supply-return difference**, **Static pressure** (in. w.c.), **Economizer** (% open), and counts of zones calling for heat, calling for cooling and waiting. Zone thermostats are linked to the unit that serves them. The zone controller object is not in Pelican's published API documentation, so this part may change if Pelican changes it. If Pelican stops returning it or changes its shape, the thermostats keep working: after 3 failed polls in a row the rooftop unit's entities show as unavailable, and they come back on their own when the data returns.
- Every device on the site (thermostats, zone controllers, wireless repeaters, gateway) gets a diagnostic **Last restart** time from Pelican's device list; repeaters and the gateway appear as devices of their own.
- Polls every 2 minutes (the device list every 10 minutes). After a change, made from Home Assistant, the Pelican app or a thermostat (not by the schedule), it refreshes straight away and polls every minute for the next 30 minutes.
- Services for one-time events (see below), so Home Assistant can plan comfort periods that Pelican itself runs.
- Credentials are entered in the Home Assistant setup form and stored only in your Home Assistant instance. If the password changes, Home Assistant asks for it again (after two polls in a row with a login error), keeping your groups and settings.

## Install (HACS)
HACS → ⋮ → Custom repositories → add this repo URL, type **Integration** → Download → restart Home Assistant → Settings → Devices & services → Add integration → **Pelican Wireless**.

## Schedule groups

Group thermostats and give each group a weekly schedule drawn in Home Assistant. Pelican then runs it itself, even when Home Assistant or the internet is down.

1. Create a **schedule helper** for the group: Settings → Devices & services → Helpers → Create helper → Schedule. Draw the occupied hours (up to 6 blocks a day). A block can carry its own settings as data, e.g. `heat: 70`.
2. Settings → Devices & services → Pelican Wireless → **Configure** → Add a schedule group: name, thermostats, the schedule helper, and the occupied and unoccupied settings (mode, heat, cool, fan). Groups can be renamed, edited and deleted there at any time; a thermostat can be in one group.
3. Home Assistant writes the week to a Pelican **shared schedule** called `HA <group name>`, puts the group's thermostats on it and applies the current settings. Editing the schedule helper or the group pushes the change within a few minutes; only changed days are rewritten. Each group has a device with a **Schedule status** sensor (the week as written, last push, errors; **Partly in sync** means the week is written but a thermostat refused, and it is retried at the next sync) and a **Push schedule now** button.

Pelican can't read schedules back, so Home Assistant keeps a copy of what it last wrote. Under Configure → Settings you can name an existing Pelican schedule for thermostats taken out of a group; otherwise they stay on the group's schedule until changed.

## Override all

The **Override all thermostats** device changes every thermostat at once, as if someone walked up to each one: choose the mode, heat and cool settings, fan and keypads (unchanged, locked or unlocked), then press **Apply to ALL thermostats**. The settings are pushed straight to every thermostat; nothing is booked, so each thermostat's own schedule takes over again at its next set time. Setpoints are kept within each thermostat's own limits. **Last override** shows what was pushed, when, and to how many thermostats.

**Shelter in place (close outside air)** turns Outside Ventilation off on every thermostat, the setting Pelican's own Shelter-in-Place uses to close the outside air damper. Heating, cooling and the fan keep running. While it's on, Home Assistant turns ventilation off again on any thermostat a schedule switches back on. Turning it off puts each thermostat back on its own earlier setting; if a thermostat refuses (say it's offline), it is retried after each poll, and its name shows in the switch's `not_restored_yet` attribute until it takes. It only affects equipment Pelican controls.

## Schedules and events

Pelican's API can write a thermostat's recurring schedule but cannot read it back, so Home Assistant manages comfort periods as **one-time events** instead. Pelican stores and runs events itself, even when Home Assistant or the internet is down, and they can be read back to check and deleted. Outside an event a thermostat follows its normal Pelican schedule, which stays as the fallback.

- `pelican.get_events` lists current and upcoming events, including ones made in the Pelican app.
- `pelican.set_event` (administrators only) creates an event on one or more thermostats (date, start, end, mode, heat/cool settings, fan, keypad), then reads Pelican's copy back and reports, per thermostat, `written`, `verified` and any `problems`. A thermostat that refuses doesn't stop the others. Events can't cross midnight. Home Assistant's events get ids like `ha-<serial>-<yyyymmdd>-<hhmm>`, so sending the same event again updates it.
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

## Long-term history

Home Assistant keeps detailed history for about 10 days. If the **InfluxDB** integration (v1, for example with the InfluxDB app) records Home Assistant's states, `pelican.history_query` (administrators only) reads that long history: one InfluxQL `SELECT` or `SHOW` statement at a time, using the InfluxDB integration's own connection. Writes, `SELECT ... INTO` and admin statements are refused. Up to 2000 rows are returned by default (`max_rows`, at most 20000); summarize long ranges with `GROUP BY time(...)`.

```yaml
action: pelican.history_query
data:
  query: >-
    SELECT mean("value") FROM "°F"
    WHERE "entity_id" = 'ac_2_rooftop_unit_outside_air' AND time > now() - 7d
    GROUP BY time(1h)
response_variable: result
```
