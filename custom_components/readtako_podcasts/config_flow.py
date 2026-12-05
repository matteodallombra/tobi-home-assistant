"""Pair one Tobi podcast library."""

from hashlib import sha256
import re

from homeassistant import config_entries
import voluptuous as vol

from .const import DOMAIN, PAIRING_CODE_HASH


class TobiConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Set up a dedicated credential for the Tobi bookmark endpoint."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors = {}
        if user_input is not None:
            code = user_input["pairing_code"].strip().lower()
            if re.fullmatch(r"[0-9a-f]{64}", code):
                return self.async_create_entry(
                    title="Tobi Podcasts",
                    data={PAIRING_CODE_HASH: sha256(code.encode()).hexdigest()},
                )
            errors["pairing_code"] = "invalid_code"

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required("pairing_code"): str}),
            errors=errors,
        )
