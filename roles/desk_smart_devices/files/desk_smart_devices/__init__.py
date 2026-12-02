"""HA observations over all three mesh endpoints, power writes through the root bridge."""
import asyncio
from datetime import timedelta
import json
import logging
import secrets
import re
from homeassistant.exceptions import HomeAssistantError
from pathlib import Path
import time

from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.area_registry import async_get as async_get_area_registry
from homeassistant.helpers.device_registry import async_get as async_get_device_registry
from homeassistant.helpers.config_validation import empty_config_schema
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.helpers.entity_registry import async_get as async_get_entity_registry
from homeassistant.util import slugify
from .model import entity_name, NODES, catalog, select, identity

DOMAIN = 'desk_smart_devices'
CONFIG_SCHEMA = empty_config_schema(DOMAIN)
_LOGGER = logging.getLogger(__name__)


class SmartDevicesCoordinator(DataUpdateCoordinator):
    def __init__(self,hass,devices):
        super().__init__(hass,_LOGGER,name=DOMAIN,update_interval=timedelta(seconds=5),always_update=False)
        self.devices = devices
        self.session = async_create_clientsession(hass,trust_env=False)
        self.received_at = None

    async def endpoint(self,node,ip):
        try:
            async with asyncio.timeout(2):
                # Fixed literal mesh hosts only; no proxy, redirects, tokens or commands.
                async with self.session.get(f'http://{ip}:20227/status',allow_redirects=False,
                                            proxy=None) as response:
                    if response.status != 200:
                        return node,None
                    raw = bytearray()
                    while chunk := await response.content.read(4096):
                        raw.extend(chunk)
                        if len(raw) > 65536:
                            return node,None
                    return node,json.loads(raw)
        except (OSError,TimeoutError,ValueError):
            return node,None
        except Exception:
            # aiohttp transport failures must clear old data, not retain a good state.
            return node,None

    async def async_set(self,key,value):
        if not re.fullmatch('power|channel_[1-4]',key[1]):raise HomeAssistantError('Only power/channel on/off is supported')
        row=(self.data or {}).get(key,{})
        if (type(value) is not bool or row.get('owner') not in NODES or not row.get('generation')
                or self.received_at is None or not 0<=time.monotonic()-self.received_at<15
                or row.get('observed_at') is None or not 0<=time.time()-row['observed_at']<15):
            raise HomeAssistantError('Smart device owner/state unavailable')
        if row.get('write_enabled') is not True:raise HomeAssistantError('writes_disabled')
        request=dict(action='smart_devices_set',value=dict(device=key[0],capability=key[1],value=value,
            node=row['owner'],generation=row['generation'],request_id=secrets.token_hex(16)))
        writer=None
        try:
            async with asyncio.timeout(7):
                reader,writer=await asyncio.open_unix_connection('/run/desk-cluster/bridge.sock',limit=4096)
                writer.write(json.dumps(request).encode()+b'\n');await writer.drain()
                raw=await reader.readline()
                if len(raw)>4096:raise ValueError('Bridge size')
                answer=json.loads(raw)
            result=answer.get('value',{}) if answer.get('ok') is True else {}
            state=result.get('state','rejected')
            if state!='confirmed':
                raise HomeAssistantError('Smart device toggle '+state+'; no automatic retry')
            # Read-back was confirmed by the owner. Refresh ordinary observations;
            # never populate state from the requested ON/OFF value.
            await self.async_request_refresh()
        except HomeAssistantError:raise
        except Exception as error:
            raise HomeAssistantError('Smart device toggle unknown; no automatic retry') from error
        finally:
            if writer:
                writer.close()
                try:await writer.wait_closed()
                except (OSError,ConnectionError):pass

    async def _async_update_data(self):
        responses = dict(await asyncio.gather(*(self.endpoint(n,ip) for n,ip in NODES.items())))
        self.received_at = time.monotonic()
        return select(self.devices,responses)


async def async_setup(hass,config):
    if DOMAIN in config:
        hass.async_create_task(hass.config_entries.flow.async_init(
            DOMAIN,context={'source':'import'},data={}))
    return True


def migrate_entity_ids(hass, entry, devices):
    """Rename only exact legacy defaults owned by this config entry.

    A different ID/name, nondefault modern ID or occupied target is left alone.
    Never write registry storage directly or change an integration unique ID.
    """
    registry = async_get_entity_registry(hass)
    for device in devices:
        for cap, descriptor in device['capabilities'].items():
            platform = descriptor['platform']
            unique, object_id = identity(device['id'], cap, device.get('labels',{}).get(cap))
            old_id = registry.async_get_entity_id(platform, DOMAIN, unique)
            if old_id is None:
                continue
            old = registry.async_get(old_id)
            legacy_object = device['id'] if cap=='power' else device['id']+'_'+cap
            legacy_id = platform+'.'+slugify(device['area']+' '+device['name']+' '+legacy_object)
            legacy_name = device['name'] if cap=='power' else device['name']+' '+cap
            if old is None or old.config_entry_id!=entry.entry_id or old.name is not None:
                continue
            legacy_default = (old_id==legacy_id and old.has_entity_name is False
                              and old.original_name==legacy_name)
            # Also upgrade the previous unlabelled channel default, once only.
            unlabelled = platform+'.'+identity(device['id'],cap)[1]
            channel_default = (platform=='switch' and cap.startswith('channel_')
                and old_id==unlabelled and old.has_entity_name is True
                and old.original_name in (cap.replace('_',' ').title(),entity_name(device,cap)))
            if not (legacy_default or channel_default):
                continue
            target = platform+'.'+object_id
            if target==old_id:continue
            if registry.async_get(target) is None and hass.states.get(target) is None:
                registry.async_update_entity(old_id,new_entity_id=target)


async def async_setup_entry(hass,entry):
    def load():
        return catalog(json.loads(Path(hass.config.path('.storage/desk_smart_devices')).read_text()))
    devices = await hass.async_add_executor_job(load)
    registry,areas = async_get_device_registry(hass),async_get_area_registry(hass)
    for device in devices:
        identifiers = {(DOMAIN,device['id'])}
        existing = registry.async_get_device(identifiers=identifiers)
        arguments = {}
        if existing is None:
            # Suggest only on first creation, including preserving a user's later
            # explicit unassignment (area_id=None). No registry file edits.
            label = {'aquarium':'Aquarium','workshop':'Workshop'}[device['area']]
            area = areas.async_get_area_by_name(label) or areas.async_create(label)
            arguments['suggested_area'] = area.name
        registry.async_get_or_create(config_entry_id=entry.entry_id,
            identifiers=identifiers,name=device['name'],**arguments)
    migrate_entity_ids(hass,entry,devices)
    coordinator = SmartDevicesCoordinator(hass,devices)
    hass.data[DOMAIN] = coordinator
    try:
        await coordinator.async_refresh()
        await hass.config_entries.async_forward_entry_setups(entry,['switch','sensor','light'])
    except Exception:
        await coordinator.session.close()
        hass.data.pop(DOMAIN,None)
        raise
    return True


async def async_unload_entry(hass,entry):
    if not await hass.config_entries.async_unload_platforms(entry,['switch','sensor','light']):
        return False
    coordinator = hass.data.pop(DOMAIN)
    await coordinator.async_shutdown()
    await coordinator.session.close()
    return True
