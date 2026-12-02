"""Model 0x06 RGBW observations only; all light services explicitly denied."""
from homeassistant.components.light import LightEntity, ColorMode
from homeassistant.exceptions import HomeAssistantError
from .sensor import ObservationEntity
from . import DOMAIN


async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN]
    async_add_entities([SmartDevicesLight(coordinator,d,cap) for d in coordinator.devices
        for cap,desc in d['capabilities'].items() if desc['platform']=='light'])


class SmartDevicesLight(ObservationEntity,LightEntity):
    _attr_supported_color_modes={ColorMode.RGBW}
    _attr_color_mode=ColorMode.RGBW

    @property
    def is_on(self):
        return self.coordinator.data[self.key]['value']['on'] if self.available else None

    @property
    def rgbw_color(self):
        value=self.coordinator.data[self.key]['value'] if self.available else {}
        return tuple(value['rgb'])+(value['white'],) if 'rgb' in value and 'white' in value else None

    async def async_turn_on(self,**kwargs): raise HomeAssistantError('writes_disabled')
    async def async_turn_off(self,**kwargs): raise HomeAssistantError('writes_disabled')
    async def async_toggle(self,**kwargs): raise HomeAssistantError('writes_disabled')
