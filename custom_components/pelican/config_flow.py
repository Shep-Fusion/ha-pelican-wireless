"""Config flow for Pelican Wireless."""

from __future__ import annotations

import logging
from typing import Any
import uuid

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PelicanApi, PelicanAuthError, PelicanError
from .const import (
    CONF_FALLBACK,
    CONF_GROUPS,
    CONF_IPAWS,
    CONF_IPAWS_CODES,
    CONF_IPAWS_TEST,
    CONF_SITE,
    CONF_WEB,
    DOMAIN,
    FAN_CHOICES,
    SYSTEM_CHOICES,
)
from .ipaws import parse_codes
from .groups import read_week
from .schedule import ScheduleError, group_settings, week_set_times

_LOGGER = logging.getLogger(__name__)

SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SITE): str,
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


def _clean_site(raw: str) -> str:
    """Accept 'mysite', a full URL, or 'x.officeclimatecontrol.net'."""
    site = raw.strip().lower()
    for prefix in ("https://", "http://"):
        if site.startswith(prefix):
            site = site[len(prefix):]
    return site.split("/")[0].split(".")[0]


class PelicanConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return PelicanOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None:
            site = _clean_site(user_input[CONF_SITE])
            await self.async_set_unique_id(site)
            self._abort_if_unique_id_configured()
            api = PelicanApi(
                async_get_clientsession(self.hass), site, user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
            )
            try:
                tstats = await api.get_thermostats()
            except PelicanAuthError as err:
                _LOGGER.warning("Pelican rejected the login for site %s: %s", site, err)
                errors["base"] = "invalid_auth"
            except PelicanError as err:
                _LOGGER.warning("Pelican request failed for site %s: %s", site, err)
                errors["base"] = "cannot_connect"
                placeholders["error"] = str(err)
            else:
                if not tstats:
                    errors["base"] = "no_thermostats"
                else:
                    return self.async_create_entry(
                        title=f"Pelican ({site})",
                        data={**user_input, CONF_SITE: site},
                    )
        return self.async_show_form(
            step_id="user", data_schema=SCHEMA, errors=errors, description_placeholders=placeholders
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Pelican rejected the stored login: ask for it again, keeping groups and settings."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        site = entry.data[CONF_SITE]
        errors: dict[str, str] = {}
        placeholders = {"site": site, "error": ""}
        if user_input is not None:
            api = PelicanApi(
                async_get_clientsession(self.hass), site, user_input[CONF_USERNAME], user_input[CONF_PASSWORD]
            )
            try:
                await api.get_thermostats()
            except PelicanAuthError as err:
                _LOGGER.warning("Pelican rejected the new login for site %s: %s", site, err)
                errors["base"] = "invalid_auth"
            except PelicanError as err:
                errors["base"] = "cannot_connect"
                placeholders["error"] = str(err)
            else:
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
        schema = vol.Schema(
            {
                vol.Required(CONF_USERNAME, default=entry.data.get(CONF_USERNAME, "")): str,
                vol.Required(CONF_PASSWORD): str,
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=schema, errors=errors, description_placeholders=placeholders
        )


DEFAULT_OCCUPIED = {"system": "Auto", "heat": 68, "cool": 74, "fan": "Auto"}
DEFAULT_UNOCCUPIED = {"system": "Off", "heat": 55, "cool": 90, "fan": "Auto"}


def _settings_section(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required("system", default=defaults["system"]): selector.SelectSelector(
                selector.SelectSelectorConfig(options=SYSTEM_CHOICES, mode=selector.SelectSelectorMode.DROPDOWN)
            ),
            vol.Required("heat", default=defaults["heat"]): selector.NumberSelector(
                selector.NumberSelectorConfig(min=45, max=90, step=1, unit_of_measurement="°F", mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required("cool", default=defaults["cool"]): selector.NumberSelector(
                selector.NumberSelectorConfig(min=50, max=95, step=1, unit_of_measurement="°F", mode=selector.NumberSelectorMode.BOX)
            ),
            vol.Required("fan", default=defaults["fan"]): selector.SelectSelector(
                selector.SelectSelectorConfig(options=FAN_CHOICES, mode=selector.SelectSelectorMode.DROPDOWN)
            ),
        }
    )


class PelicanOptionsFlow(OptionsFlow):
    """Schedule groups: add, edit, delete; plus the schedule for thermostats taken out of a group."""

    def __init__(self) -> None:
        self._groups: list[dict[str, Any]] | None = None
        self._editing: str | None = None

    @property
    def groups(self) -> list[dict[str, Any]]:
        if self._groups is None:
            self._groups = [dict(g) for g in self.config_entry.options.get(CONF_GROUPS, [])]
        return self._groups

    def _save(self, **extra: Any) -> ConfigFlowResult:
        return self.async_create_entry(data={**self.config_entry.options, CONF_GROUPS: self.groups, **extra})

    def _thermostats(self) -> dict[str, str]:
        coordinator = getattr(self.config_entry, "runtime_data", None)
        data = (coordinator.data if coordinator else None) or {}
        return dict(sorted(((s, d.get("name") or s) for s, d in data.items()), key=lambda kv: kv[1].lower()))

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = ["add_group"]
        if self.groups:
            options += ["edit_group", "delete_group"]
        options.append("settings")
        return self.async_show_menu(step_id="init", menu_options=options)

    async def async_step_add_group(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        self._editing = None
        return await self.async_step_group()

    async def async_step_edit_group(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._editing = user_input["group"]
            return await self.async_step_group()
        choices = [selector.SelectOptionDict(value=g["id"], label=g["name"]) for g in self.groups]
        return self.async_show_form(
            step_id="edit_group",
            data_schema=vol.Schema({vol.Required("group"): selector.SelectSelector(selector.SelectSelectorConfig(options=choices))}),
        )

    async def async_step_delete_group(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            self._groups = [g for g in self.groups if g["id"] not in user_input["groups"]]
            return self._save()
        choices = [selector.SelectOptionDict(value=g["id"], label=g["name"]) for g in self.groups]
        return self.async_show_form(
            step_id="delete_group",
            data_schema=vol.Schema(
                {vol.Required("groups"): selector.SelectSelector(selector.SelectSelectorConfig(options=choices, multiple=True))}
            ),
        )

    async def async_step_group(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        current = next((g for g in self.groups if g["id"] == self._editing), None)
        thermostats = self._thermostats()
        errors: dict[str, str] = {}
        placeholders = {"taken": "", "error": ""}
        if user_input is not None:
            name = user_input["name"].strip()
            others = [g for g in self.groups if g["id"] != self._editing]
            occupied = {**user_input["occupied"]}
            unoccupied = {**user_input["unoccupied"]}
            taken = {s: g["name"] for g in others for s in g.get("thermostats", [])}
            clash = [f"{thermostats.get(s, s)} ({taken[s]})" for s in user_input["thermostats"] if s in taken]
            if not name:
                errors["name"] = "name_required"
            elif any(g["name"].strip().lower() == name.lower() for g in others):
                errors["name"] = "name_taken"
            elif clash:
                errors["thermostats"] = "thermostat_taken"
                placeholders["taken"] = ", ".join(clash)
            elif problem := await self._check_group(user_input.get("schedule_entity"), occupied, unoccupied):
                errors["base"] = "invalid_settings"
                placeholders["error"] = problem
            else:
                group = {
                    "id": self._editing or uuid.uuid4().hex[:8],
                    "name": name,
                    "thermostats": list(user_input["thermostats"]),
                    "schedule_entity": user_input.get("schedule_entity") or "",
                    "occupied": {**occupied, "heat": int(occupied["heat"]), "cool": int(occupied["cool"])},
                    "unoccupied": {**unoccupied, "heat": int(unoccupied["heat"]), "cool": int(unoccupied["cool"])},
                }
                self._groups = others + [group]
                return self._save()
        defaults = current or {"name": "", "thermostats": [], "schedule_entity": None}
        schema: dict[Any, Any] = {
            vol.Required("name", default=defaults["name"]): selector.TextSelector(),
            vol.Required("thermostats", default=defaults["thermostats"]): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[selector.SelectOptionDict(value=s, label=n) for s, n in thermostats.items()],
                    multiple=True,
                )
            ),
        }
        key = (
            vol.Optional("schedule_entity", description={"suggested_value": defaults["schedule_entity"]})
            if defaults.get("schedule_entity")
            else vol.Optional("schedule_entity")
        )
        schema[key] = selector.EntitySelector(selector.EntitySelectorConfig(domain="schedule"))
        schema[vol.Required("occupied")] = section(
            _settings_section({**DEFAULT_OCCUPIED, **(current or {}).get("occupied", {})}), {"collapsed": False}
        )
        schema[vol.Required("unoccupied")] = section(
            _settings_section({**DEFAULT_UNOCCUPIED, **(current or {}).get("unoccupied", {})}), {"collapsed": False}
        )
        return self.async_show_form(
            step_id="group", data_schema=vol.Schema(schema), errors=errors, description_placeholders=placeholders
        )

    async def _check_group(
        self, entity_id: str | None, occupied: dict[str, Any], unoccupied: dict[str, Any]
    ) -> str | None:
        """The same checks the group's sync makes, so a form that saves also pushes."""
        try:
            occ = group_settings(occupied, "Occupied settings")
            unocc = group_settings(unoccupied, "Unoccupied settings")
            if not entity_id:
                return None
            week_set_times(await read_week(self.hass, entity_id), occ, unocc)
        except ScheduleError as err:
            return str(err)
        return None

    async def async_step_settings(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        options = self.config_entry.options
        errors: dict[str, str] = {}
        if user_input is not None:
            raw_codes = (user_input.get(CONF_IPAWS_CODES) or "").strip()
            codes = parse_codes(raw_codes)
            if user_input.get(CONF_IPAWS) and not user_input.get(CONF_IPAWS_TEST) and not codes and not (
                self.hass.config.latitude or self.hass.config.longitude
            ):
                errors[CONF_IPAWS_CODES] = "no_alert_area"
            else:
                return self._save(
                    **{
                        CONF_FALLBACK: (user_input.get(CONF_FALLBACK) or "").strip(),
                        CONF_WEB: bool(user_input.get(CONF_WEB, False)),
                        CONF_IPAWS: bool(user_input.get(CONF_IPAWS, False)),
                        CONF_IPAWS_CODES: ", ".join(codes),
                        CONF_IPAWS_TEST: bool(user_input.get(CONF_IPAWS_TEST, False)),
                    }
                )
        values = {**options, **(user_input or {})}
        return self.async_show_form(
            step_id="settings",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_FALLBACK, description={"suggested_value": values.get(CONF_FALLBACK, "")}): selector.TextSelector(),
                    vol.Optional(CONF_WEB, default=bool(values.get(CONF_WEB, False))): selector.BooleanSelector(),
                    vol.Optional(CONF_IPAWS, default=bool(values.get(CONF_IPAWS, False))): selector.BooleanSelector(),
                    vol.Optional(
                        CONF_IPAWS_CODES, description={"suggested_value": values.get(CONF_IPAWS_CODES, "")}
                    ): selector.TextSelector(),
                    vol.Optional(CONF_IPAWS_TEST, default=bool(values.get(CONF_IPAWS_TEST, False))): selector.BooleanSelector(),
                }
            ),
        )
