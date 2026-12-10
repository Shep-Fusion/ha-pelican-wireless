"""Config flow for Pelican Wireless."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PelicanApi, PelicanAuthError, PelicanError
from .const import CONF_SITE, DOMAIN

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
