"""Stable switch identities; power-only commands use confirmed owner read-back."""
import time
from homeassistant.components.switch import SwitchEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from . import DOMAIN
from .model import MAX_AGE, identity, entity_name


async def async_setup_entry(hass,entry,async_add_entities):
    coordinator = hass.data[DOMAIN]
    async_add_entities([SmartDevicesSwitch(coordinator,d,cap) for d in coordinator.devices
                        for cap,desc in d['capabilities'].items() if desc['platform']=='switch'])


class SmartDevicesSwitch(CoordinatorEntity,SwitchEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_icon = 'mdi:power-plug'

    def __init__(self,coordinator,device,capability):
        super().__init__(coordinator)
        self.key = device['id'],capability
        self._attr_unique_id,self._object_id = identity(*self.key, device.get('labels', {}).get(capability))
        self._attr_name = entity_name(device,capability)
        self.entity_id = 'switch.'+self._object_id
        self._attr_device_info = {'identifiers':{(DOMAIN,device['id'])},'name':device['name']}

    @property
    def suggested_object_id(self):
        return self._object_id

    @property
    def available(self):
        row = (self.coordinator.data or {}).get(self.key,{})
        stamp = row.get('observed_at')
        return (self.coordinator.last_update_success and self.coordinator.received_at is not None
                and 0 <= time.monotonic()-self.coordinator.received_at < MAX_AGE
                and type(stamp) in (int,float) and 0 <= time.time()-stamp < MAX_AGE
                and type(row.get('value')) is bool)

    @property
    def is_on(self):
        return self.coordinator.data[self.key]['value'] if self.available else None

    @property
    def extra_state_attributes(self):
        return self.coordinator.data[self.key].get('metadata',{}) if self.available else {}

    async def async_turn_on(self,**kwargs):
        if kwargs:raise HomeAssistantError('Only on/off is supported')
        await self.coordinator.async_set(self.key,True)

    async def async_turn_off(self,**kwargs):
        if kwargs:raise HomeAssistantError('Only on/off is supported')
        await self.coordinator.async_set(self.key,False)
