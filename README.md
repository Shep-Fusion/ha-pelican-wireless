# Pelican Wireless for Home Assistant

Unofficial custom integration for Pelican Wireless thermostats, using Pelican's cloud API (`https://<site>.officeclimatecontrol.net/api.cgi`).

- One climate entity per thermostat: temperature, humidity, heat/cool setpoints, mode (Off/Heat/Cool/Auto), fan (Auto/On), running state. The setpoint controls follow the limits set in Pelican (e.g. a heat maximum of 72°F).
- Per thermostat: a **Temperature** sensor with the room temperature to 0.1° (Home Assistant rounds the climate entity's own reading to whole °F), a **Keypad** lock (lock/unlock the thermostat's front keypad), **Run status** in words (e.g. "Heating – high (stage 2)"), **Set by** and **Occupancy** sensors, a **CO2** sensor where the thermostat reports one, a **Damper Offset** sensor, **Damper** open/closed indicator and **Damper status** in words (closed, open for ventilation, open for heating/cooling) for zoned systems, a **Discharge air** temperature where the zone has a duct sensor, a **Waiting** sensor for zones served by a zone controller, and a diagnostic **System** sensor whose attributes hold the equipment and configuration values Pelican returns.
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

## Emergency controls

An **Emergency controls** device holds the controls for an emergency. Each saves the settings it changes before touching anything, keeps them while it's on (a schedule or someone at the wall switching a thermostat back is undone after the next poll), and puts each thermostat back on its own earlier settings when turned off, retrying after each poll if one refuses. Only a person turns them off.

- **Shelter in place (close outside air)** turns Outside Ventilation off on every thermostat (the setting Pelican's own Shelter-in-Place uses) **and the economizer off on every zone controller**, so the outside air damper stays closed even if a unit would otherwise use outside air for free cooling. Heating, cooling and the fans keep running on indoor air. A thermostat whose earlier setting wasn't known is left off, not guessed.
- **Shut down *unit*** (one per zone controller, plus one for thermostats without one): every zone of that unit set to Off with its schedule off, and shelter in place on. Pelican's API can't switch a rooftop unit off directly; with no zone calling and no schedule running, it doesn't run. Schedule groups leave held thermostats alone. Turning it off restores each zone's mode and schedule; shelter in place stays on until it is turned off separately.
- **Lock all keypads:** every front keypad locked.
- **Emergency status** sensor: `Normal`, or what is on (for example `Shelter in place · Shut down AC-2`), with what turned it on.

The shelter in place switch being **on** means shelter in place was asked for. Whether it took is in its attributes, updated every poll: `outside_air_closed` (every thermostat that answers has ventilation off and every economizer is off; an offline thermostat doesn't hold this back), `confirmed` (the same, with every thermostat answering), `confirmed_at`, `pelican_reachable`, `ventilation_on`, `ventilation_unknown`, `unreachable`, `refused`, `still_closing`, `economizer_off`, `economizer_on`, `economizer_refused`, and afterwards `not_restored_yet`, `economizer_not_restored_yet` and `original_unknown`. `source`, `reason` and `activations` say what turned it on. Whenever it can't be confirmed everywhere, isn't fully restored afterwards, or its record couldn't be saved to Home Assistant's storage (a full disk), Home Assistant shows a notification saying so. If Pelican stops answering partway, closing stops at the first timeout and the rest are closed after the next good poll. Nothing is written after a failed poll. In an emergency, check the equipment itself too.

**Actions for automations:**
- `pelican.activate_emergency`: `action` (`shelter`, `shutdown` for every unit, or `lock_keypads`), `source` and `reason` (shown on the switches). When an email asked for it, pass `email_sender` and `email_headers` (the IMAP event's sender and headers).
- `pelican.check_emergency_email`: whether an email may be forwarded, for example to a chat channel, during shelter in place. Only when shelter in place is on, the email comes from the sender whose email turned it on (its domain, or the exact address at a public mail provider such as Gmail), and Gmail verified that sender (DMARC pass in the topmost `Authentication-Results` header). A sender is only remembered if Gmail verified it. So no other email in the inbox (a sign-in code, for example) can be forwarded this way, and neither can a forged one.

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
- **`pelican_public_alert` event:** fired once for each new alert or update, with the same fields plus `at_building`, `msg_type` (`Alert` or `Update`) and `replaces` (the alerts an update replaced), for automations (for example, post it to Slack or close outside air when a shelter-in-place order covers the building).
- **`pelican_public_alert_ended` event:** fired once when the issuer cancels an alert being tracked (`msg_type` `Cancel`), or updates it so it no longer covers the area (`in_area` false), with the issuer's text and `replaces`. Alerts that simply reach their expiry time are dropped quietly: an expiry time is the issuer's estimate, not an all-clear. Every active alert is listed in the sensors' attributes.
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

For room temperatures, query each zone's **Temperature** sensor (`<zone>_temperature` in `"°F"`), which keeps Pelican's 0.1° readings. The climate entity's `current_temperature` is rounded to whole degrees.

## Exporting Pelican's history

Pelican keeps each thermostat's readings (every few minutes) on its own servers. `pelican.export_history` (administrators only, read-only) reads them for a date range, all thermostats at once, and saves a CSV in the `pelican_exports` folder of the Home Assistant configuration folder, one row per reading: zone, time, temperature, run status, mode, setpoints, fan, set by and occupancy. It asks Pelican for six hours at a time with a short pause in between, and exports at most 62 days per run.

```yaml
action: pelican.export_history
data:
  start: "2026-01-01"
  end: "2026-01-14"   # optional, default today
```

### Importing it into InfluxDB

`pelican.import_history` (administrators only) copies the same history into the InfluxDB v1 database Home Assistant records to, for example to fill in days from before the **Temperature** sensors existed. Pelican keeps about four weeks. It writes:

- the room temperature into each zone's Temperature sensor series (`"°F"`, `<zone>_temperature`), so that series starts earlier;
- every reading in full into the `pelican_history` measurement, tagged with `entity_id` (the zone, e.g. `front_office`) and `zone` (its name in Pelican): `temperature`, `run_status`, `system`, `heat_setting`, `cool_setting`, `fan`, `set_by` and `occupancy`.

Importing the same days again overwrites them instead of adding duplicates, and nothing is deleted. Pelican's times are read in Home Assistant's time zone. Each day takes a few seconds; import long ranges a week or so at a time.

```yaml
action: pelican.import_history
data:
  start: "2026-01-01"
  end: "2026-01-07"   # optional, default today
```

