"""Model 0x06 RGBW observations; services accept on/off only."""
from homeassistant.components.light import LightEntity, ColorMode
from homeassistant.exceptions import HomeAssistantError
from .sensor import ObservationEntity
from . import DOMAIN


async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN]
    async_add_entities([SmartDevicesLight(coordinator,d,cap) for d in coordinator.devices
        for cap,desc in d['capabilities'].items() if desc['platform']=='light'])


class SmartDevicesLight(ObservationEntity,LightEntity):
    _attr_supported_color_modes={ColorMode.ONOFF}
    _attr_color_mode=ColorMode.ONOFF

    @property
    def is_on(self):
        return self.coordinator.data[self.key]['value']['on'] if self.available else None

    @property
    def extra_state_attributes(self):
        # ONOFF mode makes HA drop rgbw_color, so expose the observed colour
        # read-only as attributes instead of offering a colour picker.
        if not self.available:return {}
        data=self.coordinator.data[self.key]
        attrs=dict(data.get('metadata',{}))
        value=data['value']
        if 'rgb' in value and 'white' in value:
            attrs['observed_rgbw']=list(value['rgb'])+[value['white']]
        return attrs

    async def async_turn_on(self,**kwargs):
        if kwargs:raise HomeAssistantError('Only on/off is supported')
        await self.coordinator.async_set(self.key,True)

    async def async_turn_off(self,**kwargs):
        if kwargs:raise HomeAssistantError('Only on/off is supported')
        await self.coordinator.async_set(self.key,False)

    async def async_toggle(self,**kwargs):
        if not self.available:raise HomeAssistantError('Light state unavailable')
        if kwargs:raise HomeAssistantError('Only on/off is supported')
        await self.coordinator.async_set(self.key,not self.is_on)
