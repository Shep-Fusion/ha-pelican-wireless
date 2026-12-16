# Pelican Wireless for Home Assistant

Unofficial custom integration for Pelican Wireless thermostats, using Pelican's cloud API (`https://<site>.officeclimatecontrol.net/api.cgi`).

- One climate entity per thermostat: temperature, humidity, heat/cool setpoints, mode (Off/Heat/Cool/Auto), fan (Auto/On), running state. The setpoint controls follow the limits set in Pelican (e.g. a heat maximum of 72°F).
- Per thermostat: a **Keypad** lock (lock/unlock the thermostat's front keypad), **Run status** in words (e.g. "Heating – high (stage 2)"), **Set by** and **Occupancy** sensors, a **CO2** sensor where the thermostat reports one, a **Damper Offset** sensor, **Damper** open/closed indicator and **Damper status** in words (closed, open for ventilation, open for heating/cooling) for zoned systems, a **Discharge air** temperature where the zone has a duct sensor, a **Waiting** sensor for zones served by a zone controller, and a diagnostic **System** sensor whose attributes hold the equipment and configuration values Pelican returns.
- Per Pelican zone controller (the controller that runs a rooftop unit), a device with **Status** (Off, Fan only, Heating/Cooling low or high stage), **Supply air**, **Return air** and **Outside air** temperatures, **Supply-return difference**, **Static pressure** (in. w.c.), **Economizer** (% open), and counts of zones calling for heat, calling for cooling and waiting. Zone thermostats are linked to the unit that serves them. The zone controller object is not in Pelican's published API documentation, so this part may change if Pelican changes it. If Pelican stops returning it or changes its shape, the thermostats keep working: after 3 failed polls in a row the rooftop unit's entities show as unavailable, and they come back on their own when the data returns.
- Every device on the site (thermostats, zone controllers, wireless repeaters, gateway) gets a diagnostic **Last restart** time from Pelican's device list; repeaters and the gateway appear as devices of their own.
- Polls every 2 minutes (the device list every 10 minutes). After a change, made from Home Assistant, the Pelican app or a thermostat (not by the schedule), it refreshes straight away and polls every minute for the next 30 minutes.
- Services for one-time events (see below), so Home Assistant can plan comfort periods that Pelican itself runs.
- Credentials are entered in the Home Assistant setup form and stored only in your Home Assistant instance, and are masked out of every error and log message. If the password changes, Home Assistant asks for it again (after two polls in a row with a login error on the thermostat request), keeping your groups and settings. A refusal of the optional zone controller or device requests never counts as a login error, and neither does a server error from Pelican (an outage, whatever its message says).
- A timeout or outage is just a failed poll. If Pelican refuses the extra thermostat details (schedule name, outside ventilation, setpoint limits) while the basic ones work, those details count as unknown for that poll; after 3 refusals in a row it keeps to the basic details and tries the full list again every 30 minutes. Schedule groups and shelter in place never act on an unknown value.
- Thermostats, units and devices added to the site later appear on their own (the integration reloads). A first CO2 reading or a new remote sensor reloads at most once every 30 minutes.

## Install (HACS)
HACS → ⋮ → Custom repositories → add this repo URL, type **Integration** → Download → restart Home Assistant → Settings → Devices & services → Add integration → **Pelican Wireless**.

## Schedule groups

Group thermostats and give each group a weekly schedule drawn in Home Assistant. Pelican then runs it itself, even when Home Assistant or the internet is down.

1. Create a **schedule helper** for the group: Settings → Devices & services → Helpers → Create helper → Schedule. Draw the occupied hours. Pelican allows 12 changes a day and every day starts with one at midnight, so up to 5 blocks a day, or 6 if one starts at midnight; the group form checks this. A block can carry its own settings as data, e.g. `heat: 70`.
2. Settings → Devices & services → Pelican Wireless → **Configure** → Add a schedule group: name, thermostats, the schedule helper, and the occupied and unoccupied settings (mode, heat, cool, fan). Groups can be renamed, edited and deleted there at any time; a thermostat can be in one group.
3. Home Assistant writes the week to a Pelican **shared schedule** called `HA <group name>`, puts the group's thermostats on it and applies the current settings. Editing the schedule helper or the group pushes the change within a few minutes; only changed days are rewritten. Each group has a device with a **Schedule status** sensor (the week as written, last push, errors; **Partly in sync** means the week is written but a thermostat refused, and it is retried at every sync until it takes) and a **Push schedule now** button.

Pelican can't read schedules back, so Home Assistant keeps a copy of what it last wrote. Before each day is written, the copy notes it as unfinished, so if Pelican stops partway through a push, or Home Assistant restarts mid-push, the next sync writes those days again, leftover set times included. Thermostats that missed their settings (refused, or missing from Pelican's answer) show as **Partly in sync** and are retried until they take. When a group is renamed, its old Pelican schedule is deleted only once every thermostat in the group shows up on the new one, every thermostat taken out has moved off it, and nothing else uses it. A deleted group's cleanup never touches a thermostat another group has taken, or a schedule name another group now uses. Under Configure → Settings you can name an existing Pelican schedule for thermostats taken out of a group; otherwise they stay on the group's schedule until changed.

## Override all

The **Override all thermostats** device changes every thermostat at once, as if someone walked up to each one: choose the mode, heat and cool settings, fan and keypads (unchanged, locked or unlocked), then press **Apply to ALL thermostats**. The settings are pushed straight to every thermostat; nothing is booked, so each thermostat's own schedule takes over again at its next set time. Setpoints are kept within each thermostat's own limits. **Last override** shows what was pushed, when, to how many thermostats, and which ones refused.

**Shelter in place (close outside air)** turns Outside Ventilation off on every thermostat, the setting Pelican's own Shelter-in-Place uses to close the outside air damper. Heating, cooling and the fan keep running. While it's on, Home Assistant turns ventilation off again on any thermostat a schedule switches back on. Each thermostat's earlier setting is saved before anything is changed, so a restart or a thermostat missing from a poll doesn't lose it. Turning it off puts each thermostat back on its own earlier setting; if a thermostat refuses (say it's offline), it is retried after each poll until it takes. A thermostat whose earlier setting wasn't known is left off, not guessed. It only affects equipment Pelican controls.

The switch being **on** means shelter in place was asked for. Whether it took is in its attributes, updated every poll: `confirmed` (true only when the latest poll succeeded and every thermostat in it reports outside ventilation off; never after a failed poll or with no thermostats), `confirmed_at`, `pelican_reachable`, `ventilation_on`, `ventilation_unknown`, `unreachable`, `refused`, `still_closing`, and afterwards `not_restored_yet` and `original_unknown`. Whenever it can't be confirmed everywhere, ventilation isn't fully restored afterwards, or its record couldn't be saved to Home Assistant's storage (a full disk), Home Assistant shows a notification saying so, and removes it once all is well. Outside air is closed even if the record can't be saved. If Pelican stops answering partway (a network drop), closing stops at the first timeout instead of waiting one out per thermostat; the rest show as *not reached yet* (`pelican_not_answering`), not as refused, and are closed after the next good poll. Nothing is written after a failed poll. An unreachable thermostat is tried once, then again only once it answers. In an emergency, check the thermostats themselves too.

## Schedules and events

Pelican's API can write a thermostat's recurring schedule but cannot read it back, so Home Assistant manages comfort periods as **one-time events** instead. Pelican stores and runs events itself, even when Home Assistant or the internet is down, and they can be read back to check and deleted. Outside an event a thermostat follows its normal Pelican schedule, which stays as the fallback.

- `pelican.get_events` lists current and upcoming events, including ones made in the Pelican app, from every Pelican site set up.
- `pelican.set_event` (administrators only) creates an event on one or more thermostats (date, start, end, mode, heat/cool settings, fan, keypad), then reads Pelican's copy back and reports, per thermostat, `written`, `verified` and any `problems`. A thermostat that refuses doesn't stop the others. If the action is called without asking for its response (`response_variable`), anything short of a verified event (refused, not found afterwards, different settings, or couldn't be checked) raises an error instead, so an automation can't miss it. Heat and cool settings must be between 40 and 99°. Events can't cross midnight. Home Assistant's events get ids like `ha-<serial>-<yyyymmdd>-<hhmm>`, so sending the same event again updates it.
- `pelican.delete_event` (administrators only) deletes events by id, or Home Assistant's own events on given thermostats (optionally on one date), on the site each event belongs to, and reports which were `deleted`, which are still there (`remaining`) and which couldn't be checked (`unverified`). An id found on more than one site isn't deleted. Events made in the Pelican app are only deleted by id.
- `pelican.api_get` (administrators only) is a read-only request to the Pelican API, for diagnostics. With more than one Pelican site set up, say which with `site` (its Pelican site name or the integration entry's id).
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

## Website details (optional)
Pelican's documented API can't read schedules back or show a rooftop unit's individual outputs, but Pelican's own website can. Turn on **Read extra details from the Pelican website** under Settings → Devices & services → Pelican Wireless → Configure → Settings to add:

- **Rooftop unit:** fan speed (the variable-speed fan signal as % of 0–10 V), economizer enabled, and the economizer's last self-test result with its state and fault codes.
- **Each thermostat:** a *Pelican schedule* sensor naming the schedule it is on, with that schedule's week and any holiday schedule.
- **Pelican schedules** device: one sensor per shared schedule (how many zones use it, its week and setpoint limits), one per holiday schedule, and *Upcoming holidays* from Pelican's calendar.

It only reads, never changes anything, and logs in to the website with the same username and password. Rooftop unit outputs are read every 5 minutes, schedules and holidays every 30. The website's pages are not a published API: if Pelican changes them, only these extra entities become unavailable; thermostats, schedule groups and Override all keep working through the API.

## Public emergency alerts (optional)

Turn on **Public emergency alerts (FEMA IPAWS)** under **Configure → Settings** to read FEMA's open IPAWS All-Hazards Information Feed: the same official alerts that reach phones (WEA), TV and radio (EAS) and weather radio. The feed is free and needs no account or PIN.

- **Counties:** enter six-digit SAME codes, separated by commas: a 0 followed by the county's 5-digit FIPS code (for example `048201`). Alerts naming these counties are listed. Leave it empty to list only alerts whose mapped area covers Home Assistant's Home location.
- **Active alerts** sensor: how many alerts are active, with each alert's event, event codes (SAME/NWS), response type (for example `Shelter` or `Evacuate`), distance in miles from the Home location to the alert's drawn area (0 inside it), headline, severity, area, instruction and expiry as attributes.
- **Alert at this building** indicator: on while an alert's polygon or circle covers the Home location, or while an alert covers a whole listed county.
- **`pelican_public_alert` event:** fired once for each new alert, with the same fields plus `at_building`, for automations (for example, post it to Slack or close outside air when a shelter-in-place order covers the building).
- **Use FEMA's test feed:** for trying it out. FEMA's test feed carries made-up alerts, which are listed whatever their area. Turn it off for real alerts.

The feed is read every two minutes, the most often FEMA asks for. Updates and cancellations retire the alerts they replace, and alerts drop off when they expire. Active alerts survive a restart. Alerts are shown as issued: FEMA's usage policy is not to change their meaning or use them for advertising.

## Long-term history

Home Assistant keeps detailed history for about 10 days. If the **InfluxDB** integration (v1, for example with the InfluxDB app) records Home Assistant's states, `pelican.history_query` (administrators only) reads that long history: one InfluxQL `SELECT` or `SHOW` statement at a time, using the InfluxDB integration's own connection. Writes, `SELECT ... INTO` and admin statements are refused. Up to 2000 rows are returned by default (`max_rows`, at most 20000), and answers over 5 MB are refused; summarize long ranges with `GROUP BY time(...)`.

```yaml
action: pelican.history_query
data:
  query: >-
    SELECT mean("value") FROM "°F"
    WHERE "entity_id" = 'ac_2_rooftop_unit_outside_air' AND time > now() - 7d
    GROUP BY time(1h)
response_variable: result
```

## Exporting Pelican's history

Pelican keeps each thermostat's readings (every few minutes) on its own servers. `pelican.export_history` (administrators only, read-only) reads them for a date range, all thermostats at once, and saves a CSV in the `pelican_exports` folder of the Home Assistant configuration folder, one row per reading: zone, time, temperature, run status, mode, setpoints, fan, set by and occupancy. It asks Pelican for six hours at a time with a short pause in between, and exports at most 62 days per run.

```yaml
action: pelican.export_history
data:
  start: "2026-01-01"
  end: "2026-01-14"   # optional, default today
```
