# Pelican Wireless for Home Assistant

Unofficial custom integration for Pelican Wireless thermostats, using Pelican's cloud API (`https://<site>.officeclimatecontrol.net/api.cgi`).

- One climate entity per thermostat: temperature, humidity, heat/cool setpoints, mode (Off/Heat/Cool/Auto), fan (Auto/On), running state. The setpoint controls follow the limits set in Pelican (e.g. a heat maximum of 72°F).
- Per thermostat: a **Keypad** lock (lock/unlock the thermostat's front keypad), **Run status** in words (e.g. "Heating – high (stage 2)"), **Set by** and **Occupancy** sensors, a **CO2** sensor where the thermostat reports one, a **Damper Offset** sensor, **Damper** open/closed indicator and **Damper status** in words (closed, open for ventilation, open for heating/cooling) for zoned systems, a **Discharge air** temperature where the zone has a duct sensor, a **Waiting** sensor for zones served by a zone controller, and a diagnostic **System** sensor whose attributes hold the equipment and configuration values Pelican returns.
- Per Pelican zone controller (the controller that runs a rooftop unit), a device with **Status** (Off, Fan only, Heating/Cooling low or high stage), **Supply air**, **Return air** and **Outside air** temperatures, **Supply-return difference**, **Static pressure** (in. w.c.), **Economizer** (% open), and counts of zones calling for heat, calling for cooling and waiting. Zone thermostats are linked to the unit that serves them. The zone controller object is not in Pelican's published API documentation, so this part may change if Pelican changes it.
- Every device on the site (thermostats, zone controllers, wireless repeaters, gateway) gets a diagnostic **Last restart** time from Pelican's device list; repeaters and the gateway appear as devices of their own.
- Polls every 2 minutes (the device list every 10 minutes). After a change, made from Home Assistant, the Pelican app or a thermostat (not by the schedule), it refreshes straight away and polls every minute for the next 30 minutes.
- Credentials are entered in the Home Assistant setup form and stored only in your Home Assistant instance.

## Install (HACS)
HACS → ⋮ → Custom repositories → add this repo URL, type **Integration** → Download → restart Home Assistant → Settings → Devices & services → Add integration → **Pelican Wireless**.
