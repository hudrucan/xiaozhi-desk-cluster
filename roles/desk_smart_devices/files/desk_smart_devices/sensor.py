"""Read-only measurements; no inferred energy total/reset semantics."""
import time
from homeassistant.components.sensor import SensorEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from . import DOMAIN
from .model import MAX_AGE, identity, entity_name, canonical, next_schedule


async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN]
    entities=[SmartDevicesSensor(coordinator,d,cap) for d in coordinator.devices
        for cap,desc in d['capabilities'].items() if desc['platform']=='sensor']
    for device in coordinator.devices:
        entities.append(DetailSensor(coordinator,device,'next_schedule'))
        if any(cap.startswith('channel_') for cap in device['capabilities']):
            entities.append(DetailSensor(coordinator,device,'pulse'))
        if any(desc['platform']=='light' for desc in device['capabilities'].values()):
            entities.append(DetailSensor(coordinator,device,'color'))
    async_add_entities(entities)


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


class DetailSensor(CoordinatorEntity,SensorEntity):
    _attr_should_poll=False
    _attr_has_entity_name=True

    def __init__(self,coordinator,device,kind):
        super().__init__(coordinator)
        self.device,self.kind=device,kind
        self._attr_unique_id=f'desk_smart_devices:detail:{len(device["id"])}:{device["id"]}:{kind}'
        self.entity_id=f'sensor.{device["id"]}_{kind}'
        self._attr_name={'next_schedule':'Next schedule','pulse':'Pulse','color':'Color'}[kind]
        self._attr_device_info={'identifiers':{(DOMAIN,device['id'])},'name':device['name']}
        if kind=='pulse':self._attr_native_unit_of_measurement='s'

    @property
    def suggested_object_id(self):return self.entity_id.split('.',1)[1]

    @property
    def available(self):
        if (not self.coordinator.last_update_success or self.coordinator.received_at is None
                or not 0<=time.monotonic()-self.coordinator.received_at<MAX_AGE):return False
        return any(type(row.get('observed_at')) in (int,float) and 0<=time.time()-row['observed_at']<MAX_AGE
                   for row in self.rows())

    def rows(self):
        return [(self.coordinator.data or {}).get((self.device['id'],cap),{}) for cap in self.device['capabilities']]

    def schedules(self):
        values=[row.get('metadata',{}) for row in self.rows()]
        return next((v for v in values if str(v.get('schedule_status','')).startswith('cloud')),
                    next((v for v in values if 'timers' in v),{}))

    @property
    def native_value(self):
        if not self.available:return None
        if self.kind=='next_schedule':
            meta=self.schedules()
            if meta.get('schedule_status') not in ('cloud','local_fields'):return None
            updated=meta.get('schedule_updated_at')
            if meta['schedule_status']=='cloud' and (type(updated) not in (int,float) or not 0<=time.time()-updated<=630):return None
            return next_schedule(meta.get('timers',[]),device=self.device)
        if self.kind=='pulse':
            values=[row.get('metadata',{}) for row in self.rows()]
            widths=[v['pulse_width_ms']/1000 for v in values if v.get('pulse')=='on' and type(v.get('pulse_width_ms')) is int]
            return widths[0] if widths and len(set(widths))==1 else None
        for row in self.rows():
            value=row.get('value');rgb=value.get('rgb') if isinstance(value,dict) else None
            if isinstance(rgb,list) and len(rgb)==3 and all(type(x) is int and 0<=x<=255 for x in rgb):
                return '#'+''.join(f'{x:02X}' for x in rgb)
        return None

    @property
    def extra_state_attributes(self):
        if not self.available:return {}
        if self.kind=='next_schedule':return dict(self.schedules(),display_timezone='Asia/Ho_Chi_Minh')
        if self.kind=='pulse':
            return {cap:row.get('metadata',{}).get('pulse_width_ms',0)/1000
                    for cap,row in zip(self.device['capabilities'],self.rows())
                    if row.get('metadata',{}).get('pulse')=='on' and type(row.get('metadata',{}).get('pulse_width_ms')) is int}
        return {}
