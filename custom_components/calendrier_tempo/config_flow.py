"""Assistant de configuration (aucun paramètre, une seule instance) et options."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import CONF_JOURS_BLEUS, DEFAULT_JOURS_BLEUS, DOMAIN, ENDPOINT_TODAY, NAME
from .coordinator import TempoApiClient, TempoApiError


class TempoConfigFlow(ConfigFlow, domain=DOMAIN):
    """Ajout de l'intégration depuis l'interface."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> TempoOptionsFlow:
        """Bouton « Configurer » de l'intégration."""
        return TempoOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Étape unique : confirmation, puis test de l'API."""
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()

        errors: dict[str, str] = {}
        if user_input is not None:
            client = TempoApiClient(async_get_clientsession(self.hass))
            try:
                await client.async_get(ENDPOINT_TODAY)
            except TempoApiError:
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(title=NAME, data={})

        return self.async_show_form(step_id="user", errors=errors)


class TempoOptionsFlow(OptionsFlow):
    """Options : afficher aussi les jours bleus dans le calendrier."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Une seule case, désactivée par défaut."""
        if user_input is not None:
            # L'enregistrement déclenche le rechargement de l'entrée (__init__.py).
            return self.async_create_entry(
                data={CONF_JOURS_BLEUS: bool(user_input[CONF_JOURS_BLEUS])}
            )

        current = bool(
            self.config_entry.options.get(CONF_JOURS_BLEUS, DEFAULT_JOURS_BLEUS)
        )
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {vol.Required(CONF_JOURS_BLEUS, default=current): bool}
            ),
        )
