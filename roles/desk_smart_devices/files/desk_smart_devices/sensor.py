"""Read-only measurements; no inferred energy total/reset semantics."""
import time
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from . import DOMAIN
from .model import MAX_AGE, identity, entity_name, canonical


async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN]
    async_add_entities([SmartDevicesSensor(coordinator,d,cap) for d in coordinator.devices
        for cap,desc in d['capabilities'].items() if desc['platform']=='sensor'])


class ObservationEntity(CoordinatorEntity):
    _attr_should_poll=False
    _attr_has_entity_name=True

    def __init__(self,coordinator,device,capability):
        super().__init__(coordinator)
        self.key=device['id'],capability
        self.descriptor=device['capabilities'][capability]
        self._attr_unique_id,self._object_id=identity(*self.key)
        self._attr_name=entity_name(device,capability)
        self.entity_id=self.descriptor['platform']+'.'+self._object_id
        self._attr_native_unit_of_measurement=self.descriptor.get('unit')
        self._attr_device_info={'identifiers':{(DOMAIN,device['id'])},'name':device['name']}
        # No total_increasing: DP17 reset behaviour has not been established.

    @property
    def suggested_object_id(self): return self._object_id

    @property
    def available(self):
        row=(self.coordinator.data or {}).get(self.key,{})
        stamp=row.get('observed_at')
        return (self.coordinator.last_update_success and self.coordinator.received_at is not None
            and 0<=time.monotonic()-self.coordinator.received_at<MAX_AGE
            and type(stamp) in (int,float) and 0<=time.time()-stamp<MAX_AGE
            and canonical(self.descriptor,row.get('value')))



class SmartDevicesSensor(ObservationEntity,SensorEntity):
    @property
    def native_value(self):
        return self.coordinator.data[self.key]['value'] if self.available else None
