# Pelican Wireless for Home Assistant

Unofficial custom integration for Pelican Wireless thermostats, using Pelican's cloud API (`https://<site>.officeclimatecontrol.net/api.cgi`).

- One climate entity per thermostat: temperature, humidity, heat/cool setpoints, mode (Off/Heat/Cool/Auto), fan (Auto/On), running state.
- Per thermostat: a **Keypad** lock (lock/unlock the thermostat's front keypad), **Run status**, **Set by** and **Occupancy** sensors, a **CO2** sensor where the thermostat reports one, a sensor for each remote device it reports (e.g. **Supply Temperature**, **Damper Offset**), and a diagnostic **System** sensor whose attributes hold the equipment and configuration values Pelican returns (model, firmware, gateway, stages, setpoint limits, remote sensors, and so on).
- Polls every 60 seconds.
- Credentials are entered in the Home Assistant setup form and stored only in your Home Assistant instance.

## Install (HACS)
HACS → ⋮ → Custom repositories → add this repo URL, type **Integration** → Download → restart Home Assistant → Settings → Devices & services → Add integration → **Pelican Wireless**.
