"""Single public-catalog config entry imported from the stopped-Core YAML hook."""
from homeassistant.config_entries import ConfigFlow
from . import DOMAIN


class SmartDevicesConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_import(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title='Desk Smart Devices',data={})
