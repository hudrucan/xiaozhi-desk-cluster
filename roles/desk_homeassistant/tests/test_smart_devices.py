"""Offline HA adapter contract plus real installer/checkpoint roundtrip."""
import asyncio
import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

FILES = Path(__file__).resolve().parents[1]/'files'
COMPONENT = FILES.parents[1]/'desk_smart_devices/files/desk_smart_devices'
sys.path.insert(0,str(FILES))
import smart_devices_config
import snapshot
from cryptography.fernet import Fernet


def load(name,path,package=False):
    spec = importlib.util.spec_from_file_location(name,path,submodule_search_locations=[str(path.parent)] if package else None)
    module = importlib.util.module_from_spec(spec);sys.modules[name] = module;spec.loader.exec_module(module)
    return module


MODEL = load('smart_devices_public_model',COMPONENT/'model.py')
INVENTORY = MODEL.catalog(dict(version=1,devices=[dict(id=i,name=i,area='aquarium',capabilities={'power':{'platform':'switch','kind':'boolean'}})
                                      for i in ('aquarium_uv','biotope_leds')]))


def row(device,owner,value=True,**extra):
    return dict(device=device,area='aquarium',owner=owner,generation='a'*32,available=True,state='available',
                observed_at=time.time(),observed={'power':value},**extra)


def body(*rows):
    return dict(write_enabled=False,devices=list(rows))


class Mapping(unittest.TestCase):
    def test_all_three_possible_owners_and_split_devices(self):
        for node in MODEL.NODES:
            data = MODEL.select(INVENTORY,{node:body(row('aquarium_uv',node,False))})
            self.assertIs(data[('aquarium_uv','power')]['value'],False)
            self.assertIsNone(data[('biotope_leds','power')]['value'])
        result = MODEL.select(INVENTORY,{'deskb1x':body(row('aquarium_uv','deskb1x')),
            'deskb2x':body(row('biotope_leds','deskb2x',False)), 'deskb3x':body()})
        self.assertIs(result[('aquarium_uv','power')]['value'],True)
        self.assertIs(result[('biotope_leds','power')]['value'],False)

    def test_unknown_never_means_off_and_peer_cache_cannot_replace_owner(self):
        good = row('aquarium_uv','deskb1x')
        for changes in ({'owner':None},{'available':False},{'state':'unknown'},
                        {'observed_at':time.time()-16},{'observed_at':float('nan')},
                        {'observed_at':time.time()+30},{'observed':{'power':0}},
                        {'generation':None},{'observed':{}},{'observed_at':True}):
            with self.subTest(changes=changes):
                value = MODEL.select(INVENTORY,{'deskb1x':body(dict(good,**changes))})
                self.assertIsNone(value[('aquarium_uv','power')]['value'])
        self.assertIsNone(MODEL.select(INVENTORY,{'deskb2x':body(good)})[('aquarium_uv','power')]['value'])
        conflict = {'deskb1x':body(good),'deskb2x':body(row('aquarium_uv','deskb2x'))}
        self.assertIsNone(MODEL.select(INVENTORY,conflict)[('aquarium_uv','power')]['value'])
        for raw in (None,{},[],{'write_enabled':'yes','devices':[good]},body(good,good)):
            self.assertIsNone(MODEL.select(INVENTORY,{'deskb1x':raw})[('aquarium_uv','power')]['value'])

    def test_stable_identity_not_display_name_or_owner_and_catalog_extensions(self):
        unique,object_id = MODEL.identity('aquarium_uv','power')
        self.assertEqual(object_id,'aquarium_uv')
        self.assertNotEqual(MODEL.identity('a_b','c')[0],MODEL.identity('a','b_c')[0])
        extended = copy.deepcopy(INVENTORY);extended[0]['capabilities']['relay']={'platform':'switch','kind':'boolean'}
        self.assertEqual(len(MODEL.select(extended,{})),3)
        for devices in (INVENTORY+INVENTORY, [dict(INVENTORY[0],id='../unsafe')],
                        [dict(INVENTORY[0],capabilities={'power':{'platform':'light','kind':'number'}})]):
            with self.assertRaises(ValueError):MODEL.catalog(dict(version=1,devices=devices))
        self.assertEqual(unique,MODEL.identity('aquarium_uv','power')[0])
    def test_capability_labels_validate_and_keep_stable_identity(self):
        device=dict(INVENTORY[0],labels={'power':' UV Lamp '})
        normalized=MODEL.catalog(dict(version=1,devices=[device]))[0]
        self.assertEqual(normalized['labels'],{'power':'UV Lamp'})
        self.assertIsNone(MODEL.entity_name(normalized,'power'))
        for labels in (None,[],{'power':False},{'missing':'Unknown'},{'power':'a'*81},{'power':'bad\nlabel'}):
            with self.assertRaisesRegex(ValueError,'capability labels'):
                MODEL.catalog(dict(version=1,devices=[dict(device,labels=labels)]))

    def test_catalog_area_required_and_status_area_must_match(self):
        for area in (None,'garage','Aquarium',0,False,[]):
            device=dict(INVENTORY[0],area=area)
            with self.subTest(area=area),self.assertRaises(ValueError):
                MODEL.catalog(dict(version=1,devices=[device]))
        missing=dict(INVENTORY[0]);missing.pop('area')
        with self.assertRaises(ValueError):MODEL.catalog(dict(version=1,devices=[missing]))
        valid=dict(INVENTORY[0],area='workshop')
        self.assertEqual(MODEL.catalog(dict(version=1,devices=[valid]))[0]['area'],'workshop')
        wrong=row('aquarium_uv','deskb1x');wrong['area']='workshop'
        self.assertIsNone(MODEL.select(INVENTORY,{'deskb1x':body(wrong)})[('aquarium_uv','power')]['value'])



class Installer(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)/'core';self.root.mkdir()
        (self.root/'.storage').mkdir();(self.root/'.storage/auth').write_text('{"users":["keep"]}')
        (self.root/'configuration.yaml').write_text('# preserve\ndefault_config:\n')
        self.source = Path(self.tmp.name)/'catalog.json'
        self.source.write_text(json.dumps(dict(version=1,devices=INVENTORY)))

    def install(self):
        smart_devices_config.configure(self.root,self.source,COMPONENT)

    def test_inventory_export_strips_all_secrets_and_supports_new_declarations(self):
        worker = Path(self.tmp.name)/'worker.json'
        config = {'key':'DO-NOT-COPY','nats':{'password':'DO-NOT-COPY'},'devices':[
            {'id':'aquarium_uv','area':'aquarium','driver':'miio','ip':'192.168.1.9','secret_ref':'hidden'}]}
        worker.write_text(json.dumps(config))
        with patch.object(smart_devices_config,'COMPONENT',COMPONENT):
            self.assertTrue(smart_devices_config.prepare(worker,self.source))
            self.assertFalse(smart_devices_config.prepare(worker,self.source))
            value=json.loads(self.source.read_text())
            self.assertEqual(set(value['devices'][0]),{'id','name','area','capabilities'})
            self.assertNotIn('DO-NOT-COPY',self.source.read_text());self.assertNotIn('192.168',self.source.read_text())
            config['devices'][0].update(driver='future_protocol',capabilities={'relay':{'platform':'switch','kind':'boolean'}},labels={'relay':'Nutrients A'})
            worker.write_text(json.dumps(config));self.assertTrue(smart_devices_config.prepare(worker,self.source))
            self.assertEqual(json.loads(self.source.read_text())['devices'][0]['labels'],{'relay':'Nutrients A'})

    def test_stopped_hook_idempotence_and_actual_checkpoint_restore(self):
        self.install();self.install()
        self.assertEqual((self.root/'configuration.yaml').read_text().count('desk_smart_devices:'),1)
        key=Fernet.generate_key();blob,meta=snapshot.create(self.root,key,'pinned')
        restored=Path(self.tmp.name)/'restored';snapshot.unpack(blob,key,'pinned',restored)
        self.assertEqual(json.loads((restored/'.storage/desk_smart_devices').read_text())['devices'],INVENTORY)
        for name in smart_devices_config.FILES:
            self.assertEqual((restored/'custom_components/desk_smart_devices'/name).read_bytes(),(COMPONENT/name).read_bytes())
        self.assertEqual((restored/'.storage/auth').read_bytes(),(self.root/'.storage/auth').read_bytes())
        self.assertEqual(snapshot.config_digest(restored),meta['config_digest'])

    def test_optional_noop_symlink_and_yaml_conflicts_do_not_overwrite(self):
        before=(self.root/'configuration.yaml').read_bytes()
        smart_devices_config.configure(self.root,Path(self.tmp.name)/'missing',COMPONENT)
        self.assertEqual((self.root/'configuration.yaml').read_bytes(),before)
        (self.root/'custom_components').symlink_to(Path(self.tmp.name))
        with self.assertRaises(ValueError):self.install()
        (self.root/'custom_components').unlink()
        dangling=Path(self.tmp.name)/'dangling'
        dangling.symlink_to(Path(self.tmp.name)/'missing')
        with self.assertRaises(ValueError):smart_devices_config.configure(self.root,dangling,COMPONENT)
        for value in ('desk_smart_devices: {custom: value}\n','desk_smart_devices:\ndesk_smart_devices:\n'):
            (self.root/'configuration.yaml').write_text(value)
            with self.assertRaises(ValueError):self.install()
            self.assertEqual((self.root/'configuration.yaml').read_text(),value)

    def test_real_component_hook_and_role_allowlists(self):
        source=(FILES/'component_config.py').read_text().replace(
            "pathlib.Path('/usr/local/libexec/desk-homeassistant/smart_devices_config.py')",repr(FILES/'smart_devices_config.py'))
        # Execute the actual hook with its path predicate remapped, no node writes.
        source=source.replace(repr(FILES/'smart_devices_config.py'),f'pathlib.Path({str(FILES / "smart_devices_config.py")!r})')
        namespace={'__file__':str(FILES/'component_config.py'),'__name__':'hook_fixture'}
        exec(compile(source,'component_config.py','exec'),namespace)
        with patch.object(smart_devices_config,'SOURCE',self.source),patch.object(smart_devices_config,'COMPONENT',COMPONENT):
            namespace['configure'](self.root)
        self.assertTrue((self.root/'custom_components/desk_smart_devices/switch.py').exists())
        import yaml
        tasks=yaml.safe_load((FILES.parent/'tasks/smart_devices.yml').read_text())
        copy=next(t for t in tasks if 'allowlist' in t.get('name',''))
        self.assertEqual(set(copy['loop']),set(smart_devices_config.FILES))
        self.assertIn('desk_homeassistant_smart_devices_enabled',(FILES.parent/'tasks/main.yml').read_text())


class Adapter(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        class Coordinator:
            def __init__(self,*args,**kwargs):
                self.data=None;self.last_update_success=True
            async def async_refresh(self):self.data=await self._async_update_data()
            async def async_shutdown(self):pass
        class Entity:
            def __init__(self,coordinator):self.coordinator=coordinator
        class Switch:pass
        class HAError(Exception):pass
        modules={
            'homeassistant.helpers.aiohttp_client':types.SimpleNamespace(async_create_clientsession=lambda *a,**k:self.session),
            'homeassistant.helpers.config_validation':types.SimpleNamespace(empty_config_schema=lambda domain:lambda value:value),
            'homeassistant.helpers.area_registry':types.SimpleNamespace(async_get=lambda hass:self.areas),
            'homeassistant.helpers.device_registry':types.SimpleNamespace(async_get=lambda hass:self.registry),
            'homeassistant.helpers.entity_registry':types.SimpleNamespace(async_get=lambda hass:self.entity_registry),
            'homeassistant.util':types.SimpleNamespace(slugify=lambda value:__import__('re').sub('[^a-z0-9]+','_',value.lower()).strip('_')),
            'homeassistant.helpers.update_coordinator':types.SimpleNamespace(DataUpdateCoordinator=Coordinator,CoordinatorEntity=Entity),
            'homeassistant.components.switch':types.SimpleNamespace(SwitchEntity=Switch),
            'homeassistant.components.sensor':types.SimpleNamespace(SensorEntity=type('Sensor',(),{})),
            'homeassistant.components.light':types.SimpleNamespace(LightEntity=type('Light',(),{}),ColorMode=types.SimpleNamespace(RGBW='rgbw',ONOFF='onoff')),
            'homeassistant.exceptions':types.SimpleNamespace(HomeAssistantError=HAError)}
        self.patch=patch.dict(sys.modules,modules);self.patch.start();self.addCleanup(self.patch.stop)
        self.urls=[];self.entities=[];self.responses={}
        self.registry_entries={};self.entity_moves=[]
        def move(old,new_entity_id):
            value=self.registry_entries.pop(old);value.entity_id=new_entity_id
            self.registry_entries[new_entity_id]=value;self.entity_moves.append((old,new_entity_id))
        self.entity_registry=types.SimpleNamespace(
            async_get=lambda ident:self.registry_entries.get(ident),
            async_get_entity_id=lambda platform,domain,unique:next((ident for ident,row in self.registry_entries.items()
                if (row.domain,row.platform,row.unique_id)==(platform,domain,unique)),None),
            async_update_entity=move)
        self.created_areas={};self.registered={};self.suggestions=[]
        def create_area(name):
            value=types.SimpleNamespace(name=name,id=name.lower());self.created_areas[name]=value;return value
        self.areas=types.SimpleNamespace(async_get_area_by_name=lambda name:self.created_areas.get(name),async_create=create_area)
        def register(config_entry_id,identifiers,name,**kwargs):
            key=next(iter(identifiers))
            if key not in self.registered:
                self.suggestions.append(kwargs.get('suggested_area'))
                self.registered[key]=types.SimpleNamespace(area_id=kwargs.get('suggested_area'),name=name)
            elif 'suggested_area' in kwargs:
                raise AssertionError('Existing device must not be assigned an area again')
            return self.registered[key]
        self.registry=types.SimpleNamespace(async_get_device=lambda identifiers:self.registered.get(next(iter(identifiers))),
                                            async_get_or_create=register)
        outer=self
        class Response:
            def __init__(self,url):
                self.status=200
                value=outer.responses.get(url,OSError('down'))
                if isinstance(value,Exception):raise value
                self.raw=json.dumps(value).encode();self.content=self
            async def read(self,n):raw,self.raw=self.raw[:n],self.raw[n:];return raw
            async def __aenter__(self):return self
            async def __aexit__(self,*args):return False
        class Session:
            async def close(self):pass
            def get(self,url,**kwargs):
                outer.urls.append(url);outer.assertFalse(kwargs['allow_redirects'])
                return Response(url)
        self.session=Session()
        self.component=load('smart_devices_ha_fixture',COMPONENT/'__init__.py',True)
        self.switch=load('smart_devices_ha_fixture.switch',COMPONENT/'switch.py')
        self.hass=types.SimpleNamespace(data={},states=types.SimpleNamespace(get=lambda entity_id:None),config_entries=types.SimpleNamespace(async_forward_entry_setups=self.platform))
        self.entry=types.SimpleNamespace(entry_id='synthetic-entry')

    async def platform(self,entry,platforms):
        self.assertIs(entry,self.entry);self.assertEqual(platforms,['switch','sensor','light'])
        await self.switch.async_setup_entry(self.hass,entry,self.entities.extend)

    async def test_power_toggle_bridge_roundtrip_no_optimistic_state_and_unknown_errors(self):
        from unittest.mock import AsyncMock
        coordinator=self.component.SmartDevicesCoordinator(self.hass,INVENTORY)
        data=body(row('aquarium_uv','deskb1x',False));data['write_enabled']=True
        coordinator.data=MODEL.select(INVENTORY,{'deskb1x':data})
        coordinator.received_at=time.monotonic();coordinator.async_request_refresh=AsyncMock()
        sent=[]
        class Writer:
            def write(self,data):sent.append(json.loads(data))
            async def drain(self):pass
            def close(self):pass
            async def wait_closed(self):pass
        reader=types.SimpleNamespace(readline=AsyncMock(return_value=b'{"ok":true,"value":{"state":"confirmed","observed":{"power":true}}}\n'))
        with patch.object(self.component.asyncio,'open_unix_connection',AsyncMock(return_value=(reader,Writer()))) as opened:
            await coordinator.async_set(('aquarium_uv','power'),True)
            self.assertEqual(opened.call_args.args,('/run/desk-cluster/bridge.sock',))
            self.assertEqual(sent[0]['action'],'smart_devices_set')
            self.assertEqual(set(sent[0]['value']),{'device','node','generation','capability','value','request_id'})
            self.assertIs(sent[0]['value']['value'],True)
            self.assertIs(coordinator.data[('aquarium_uv','power')]['value'],False)
            self.assertEqual(coordinator.async_request_refresh.await_count,1)
            reader.readline.return_value=b'{"ok":true,"value":{"state":"unknown"}}\n'
            with self.assertRaisesRegex(Exception,'unknown'):await coordinator.async_set(('aquarium_uv','power'),False)
            self.assertEqual(len(sent),2)  # One bridge request per explicit HA call, no retry.
            with self.assertRaises(Exception):await coordinator.async_set(('aquarium_uv','power'),{'pulse':'on'})
            self.assertEqual(len(sent),2)

    async def test_local_schedules_are_attributes_and_light_only_accepts_on_off(self):
        from unittest.mock import AsyncMock
        value=body(row('aquarium_uv','deskb1x',False))
        value['devices'][0]['metadata']={'power':dict(schedule_status='local_fields',pulse='on',pulse_width_ms=4000,
            timers=[dict(type='repeat',at='0 7 * * *',enabled=True,password='private')])}
        data=MODEL.select(INVENTORY,{'deskb1x':value})
        metadata=data[('aquarium_uv','power')]['metadata']
        self.assertEqual(metadata['pulse_width_ms'],4000);self.assertNotIn('password',str(metadata))
        coordinator=types.SimpleNamespace(data=data,last_update_success=True,received_at=time.monotonic(),async_set=AsyncMock())
        entity=self.switch.SmartDevicesSwitch(coordinator,INVENTORY[0],'power')
        await entity.async_turn_on();await entity.async_turn_off()
        self.assertEqual(coordinator.async_set.await_args_list[0].args,(('aquarium_uv','power'),True))
        self.assertEqual(entity.extra_state_attributes['schedule_status'],'local_fields')

    async def test_entity_names_and_exact_id_suggestions_for_all_twelve(self):
        devices=json.loads((Path(__file__).resolve().parents[3]/'roles/desk_smart_devices/config.example.json').read_text())['devices']
        for device in devices:
            if device['driver']=='miio':device['capabilities']={'power':{'platform':'switch','kind':'boolean'}}
        devices=MODEL.catalog(dict(version=1,devices=devices))
        coordinator=types.SimpleNamespace(devices=devices)
        self.hass.data[self.component.DOMAIN]=coordinator
        sensor=load('smart_devices_ha_fixture.sensor',COMPONENT/'sensor.py')
        light=load('smart_devices_ha_fixture.light',COMPONENT/'light.py')
        entities=[]
        for platform in (self.switch,sensor,light):
            await platform.async_setup_entry(self.hass,self.entry,entities.extend)
        existing=[e for e in entities if not isinstance(e,sensor.DetailSensor)]
        self.assertEqual({e.entity_id for e in existing},{
            'switch.aquarium_uv','switch.biotope_leds','switch.co2_reactor',
            *('switch.dosing_'+label for label in ('macros','water_change','micros','fe')),
            'switch.printer_3d','sensor.printer_3d_power','sensor.printer_3d_voltage',
            'sensor.printer_3d_current','light.bar_light'})
        self.assertEqual(len(existing),12)
        self.assertEqual(len(entities),20)
        for entity in existing:
            self.assertTrue(entity._attr_has_entity_name)
            cap=entity.key[1]
            self.assertEqual(entity._attr_unique_id,MODEL.identity(*entity.key)[0])
            if cap=='power':self.assertIsNone(entity._attr_name)
        self.assertEqual(next(e for e in existing if e.key==('dosing','channel_1'))._attr_name,'Macros')
        dosing=next(d for d in devices if d['id']=='dosing')
        renamed=self.switch.SmartDevicesSwitch(coordinator,dict(dosing,labels={'channel_1':'Nutrients A'}),'channel_1')
        self.assertEqual(renamed._attr_name,'Nutrients A')
        self.assertEqual(renamed.entity_id,'switch.dosing_nutrients_a')
        self.assertEqual(renamed._attr_unique_id,MODEL.identity('dosing','channel_1')[0])

    async def test_migration_only_exact_legacy_defaults_and_free_targets(self):
        devices=json.loads((Path(__file__).resolve().parents[3]/'roles/desk_smart_devices/config.example.json').read_text())['devices']
        for device in devices:
            if device['driver']=='miio':device['capabilities']={'power':{'platform':'switch','kind':'boolean'}}
        devices=MODEL.catalog(dict(version=1,devices=devices))
        def seed(device,cap,**changes):
            platform=device['capabilities'][cap]['platform']
            old_object=device['id'] if cap=='power' else device['id']+'_'+cap
            old=platform+'.'+self.component.slugify(device['area']+' '+device['name']+' '+old_object)
            original=device['name'] if cap=='power' else device['name']+' '+cap
            data=dict(entity_id=old,domain=platform,platform=self.component.DOMAIN,
                unique_id=MODEL.identity(device['id'],cap)[0],config_entry_id=self.entry.entry_id,
                has_entity_name=False,original_name=original,name=None)
            data.update(changes);row=types.SimpleNamespace(**data)
            self.registry_entries[row.entity_id]=row
            return row
        for d in devices:
            for cap in d['capabilities']:seed(d,cap)
        # Execute actual setup_entry, before platform addition, not a standalone rename helper only.
        self.hass.config=types.SimpleNamespace(path=lambda name:'/synthetic/catalog')
        async def executor(fn):return devices
        self.hass.async_add_executor_job=executor
        await self.component.async_setup_entry(self.hass,self.entry)
        self.assertEqual(len(self.entity_moves),12)
        self.assertIn(('light.aquarium_bar_light_bar_light','light.bar_light'),self.entity_moves)
        self.assertIn(('sensor.workshop_3d_printer_printer_3d_power_w','sensor.printer_3d_power'),self.entity_moves)
        self.assertTrue(all(row.unique_id.startswith('desk_smart_devices:') for row in self.registry_entries.values()))
        self.component.migrate_entity_ids(self.hass,self.entry,devices)
        self.assertEqual(len(self.entity_moves),12) # Rerun changes nothing.
        for changes in [dict(entity_id='switch.my_uv'),dict(entity_id='switch.aquarium_aquarium_uv_aquarium_uv_2'),
                dict(name='User name'),dict(config_entry_id='other-entry'),dict(has_entity_name=True),
                dict(original_name='Other original name')]:
            self.registry_entries.clear();self.entity_moves.clear()
            row=seed(devices[0],'power',**changes)
            self.component.migrate_entity_ids(self.hass,self.entry,[devices[0]])
            self.assertFalse(self.entity_moves);self.assertIn(row.entity_id,self.registry_entries)
        self.registry_entries.clear();row=seed(devices[0],'power')
        self.registry_entries['switch.aquarium_uv']=types.SimpleNamespace(domain='switch',platform='other',unique_id='other')
        self.component.migrate_entity_ids(self.hass,self.entry,[devices[0]])
        self.assertFalse(self.entity_moves);self.assertIn(row.entity_id,self.registry_entries)
        self.registry_entries.pop('switch.aquarium_uv')
        self.hass.states.get=lambda ident:object() if ident=='switch.aquarium_uv' else None
        self.component.migrate_entity_ids(self.hass,self.entry,[devices[0]])
        self.assertFalse(self.entity_moves)

    async def test_labelled_dosing_migrates_only_previous_channel_defaults(self):
        device=MODEL.catalog(dict(version=1,devices=[dict(id='dosing',name='Dosing',area='aquarium',
            capabilities={f'channel_{i}':dict(platform='switch',kind='boolean') for i in range(1,5)},
            labels=dict(channel_1='Macros',channel_2='Water change',channel_3='Micros',channel_4='FE'))]))[0]
        def seed(cap,**changes):
            row=types.SimpleNamespace(entity_id='switch.dosing_'+cap,domain='switch',
                platform=self.component.DOMAIN,unique_id=MODEL.identity('dosing',cap)[0],
                config_entry_id=self.entry.entry_id,has_entity_name=True,
                original_name=cap.replace('_',' ').title(),name=None)
            for key,value in changes.items():setattr(row,key,value)
            self.registry_entries[row.entity_id]=row
            return row
        for i in range(1,5):seed(f'channel_{i}')
        self.component.migrate_entity_ids(self.hass,self.entry,[device])
        expected={'switch.dosing_'+label for label in ('macros','water_change','micros','fe')}
        self.assertEqual(set(self.registry_entries),expected)
        self.assertEqual(len(self.entity_moves),4)
        self.component.migrate_entity_ids(self.hass,self.entry,[device])
        self.assertEqual(len(self.entity_moves),4)
        # Later display-label changes must not rename already labelled IDs.
        self.component.migrate_entity_ids(self.hass,self.entry,[dict(device,labels={'channel_1':'New label'})])
        self.assertEqual(set(self.registry_entries),expected)
        for changes in [dict(entity_id='switch.my_pump'),dict(name='My pump'),
                        dict(config_entry_id='other'),dict(original_name='Custom original')]:
            self.registry_entries.clear();self.entity_moves.clear();row=seed('channel_1',**changes)
            self.component.migrate_entity_ids(self.hass,self.entry,[device])
            self.assertFalse(self.entity_moves);self.assertIn(row.entity_id,self.registry_entries)
        for live in (False,True):
            self.registry_entries.clear();self.entity_moves.clear();seed('channel_1')
            if live:self.hass.states.get=lambda ident:object() if ident=='switch.dosing_macros' else None
            else:self.registry_entries['switch.dosing_macros']=types.SimpleNamespace(domain='switch',platform='other',unique_id='other')
            self.component.migrate_entity_ids(self.hass,self.entry,[device])
            self.assertFalse(self.entity_moves)

    async def test_sensor_light_readonly_platforms_types_ids_and_staleness(self):
        devices=MODEL.catalog(dict(version=1,devices=[
            dict(id='printer_3d',area='workshop',capabilities={'power':dict(platform='switch',kind='boolean'),
                'power_w':dict(platform='sensor',kind='number',unit='W'),
                'voltage_v':dict(platform='sensor',kind='number',unit='V'),
                'current_a':dict(platform='sensor',kind='number',unit='A')}),
            dict(id='bar_light',area='aquarium',capabilities={'power':dict(platform='light',kind='light')})]))
        now=time.time()
        rows=[dict(device=d['id'],area=d['area'],owner='deskb2x',generation='b'*32,
            state='available',available=True,observed_at=now,observed=(dict(power=False,power_w=12.3,voltage_v=231.5,current_a=.25)
            if d['id']=='printer_3d' else dict(power=dict(on=True,rgb=[168,149,131],white=0)))) for d in devices]
        data=MODEL.select(devices,{'deskb2x':dict(write_enabled=False,devices=rows)},now)
        coordinator=types.SimpleNamespace(data=data,devices=devices,last_update_success=True,received_at=time.monotonic())
        self.hass.data['desk_smart_devices']=coordinator
        sensor=load('smart_devices_ha_fixture.sensor',COMPONENT/'sensor.py')
        light=load('smart_devices_ha_fixture.light',COMPONENT/'light.py')
        entities=[]
        for module in (self.switch,sensor,light):await module.async_setup_entry(self.hass,self.entry,entities.extend)
        self.assertEqual(len(entities),8)
        indexed={e.suggested_object_id:e for e in entities}
        self.assertFalse(indexed['printer_3d'].is_on)
        self.assertEqual(indexed['printer_3d_voltage'].native_value,231.5)
        self.assertEqual(indexed['printer_3d_current'].native_value,.25)
        lamp=indexed['bar_light'];self.assertTrue(lamp.is_on);self.assertEqual(lamp.extra_state_attributes['observed_rgbw'],[168,149,131,0])
        self.assertEqual(lamp._attr_supported_color_modes,{'onoff'})
        self.assertEqual(len({e._attr_unique_id for e in entities}),8)
        for call in (lamp.async_turn_on,lamp.async_turn_off,lamp.async_toggle):
            with self.assertRaisesRegex(Exception,'Only on/off'):await call(brightness=255)
        rows[0]['observed']['power_w']=True;rows[1]['observed']['power']['rgb']=[999,0,0]
        selected=MODEL.select(devices,{'deskb2x':dict(write_enabled=False,devices=rows)},now)
        self.assertIsNone(selected[('printer_3d','power_w')]['value']);self.assertIsNone(selected[('bar_light','power')]['value'])
        coordinator.received_at-=16
        self.assertTrue(all(not e.available for e in entities))
        self.assertIsNone(lamp.is_on);self.assertIsNone(indexed['printer_3d_voltage'].native_value)

    async def test_area_creation_and_user_move_or_explicit_unassignment_preserved(self):
        devices=copy.deepcopy(INVENTORY);devices[1]['area']='workshop'
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'.storage').mkdir()
            source=root/'.storage/desk_smart_devices';source.write_text(json.dumps(dict(version=1,devices=devices)))
            self.hass.config=types.SimpleNamespace(path=lambda p:str(root/p))
            async def executor(fn):return fn()
            self.hass.async_add_executor_job=executor
            await self.component.async_setup_entry(self.hass,self.entry)
            self.assertEqual(set(self.created_areas),{'Aquarium','Workshop'})
            self.assertEqual(self.suggestions,['Aquarium','Workshop'])
            self.registered[('desk_smart_devices','aquarium_uv')].area_id='user-choice'
            self.registered[('desk_smart_devices','biotope_leds')].area_id=None
            devices[0]['area']='workshop'  # Config change must not undo a manual move.
            source.write_text(json.dumps(dict(version=1,devices=devices)))
            await self.component.async_setup_entry(self.hass,self.entry)
            self.assertEqual(self.suggestions,['Aquarium','Workshop'])
            self.assertEqual(self.registered[('desk_smart_devices','aquarium_uv')].area_id,'user-choice')
            self.assertIsNone(self.registered[('desk_smart_devices','biotope_leds')].area_id)
            async def unload(entry,platforms):return True
            self.hass.config_entries.async_unload_platforms=unload
            self.assertTrue(await self.component.async_unload_entry(self.hass,self.entry))
            self.assertNotIn('desk_smart_devices',self.hass.data)

    async def test_yaml_import_flow_uses_single_new_domain_config_entry(self):
        calls=[]
        async def initialize(domain,**kwargs):calls.append((domain,kwargs))
        self.hass.config_entries.flow=types.SimpleNamespace(async_init=initialize)
        tasks=[]
        self.hass.async_create_task=lambda job:tasks.append(asyncio.create_task(job))
        await self.component.async_setup(self.hass,{'desk_smart_devices':{}})
        await asyncio.gather(*tasks)
        self.assertEqual(calls,[('desk_smart_devices',{'context':{'source':'import'},'data':{}})])
        await self.component.async_setup(self.hass,{})
        self.assertEqual(len(calls),1)
        class Flow:
            def __init_subclass__(cls,**kwargs):pass
            async def async_set_unique_id(self,value):self.unique=value
            def _abort_if_unique_id_configured(self):
                if getattr(self,'exists',False):raise ValueError('already_configured')
            def async_create_entry(self,**kwargs):return kwargs
        with patch.dict(sys.modules,{'homeassistant.config_entries':types.SimpleNamespace(ConfigFlow=Flow)}):
            module=load('smart_devices_ha_fixture.config_flow',COMPONENT/'config_flow.py')
            flow=module.SmartDevicesConfigFlow()
            self.assertEqual(await flow.async_step_import(),{'title':'Desk Smart Devices','data':{}})
            self.assertEqual(flow.unique,'desk_smart_devices')
            flow.exists=True
            with self.assertRaisesRegex(ValueError,'already_configured'):await flow.async_step_import()

    async def test_setup_entities_all_nodes_split_owner_and_readonly_services(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'.storage').mkdir()
            (root/'.storage/desk_smart_devices').write_text(json.dumps(dict(version=1,devices=INVENTORY)))
            self.hass.config=types.SimpleNamespace(path=lambda p:str(root/p))
            async def executor(fn):return fn()
            self.hass.async_add_executor_job=executor
            for node,ip in MODEL.NODES.items():
                self.responses[f'http://{ip}:20227/status']=body()
            self.responses['http://10.10.10.11:20227/status']=body(row('aquarium_uv','deskb1x'))
            self.responses['http://10.10.10.12:20227/status']=body(row('biotope_leds','deskb2x',False))
            self.assertTrue(await self.component.async_setup_entry(self.hass,self.entry))
        self.assertEqual(set(self.urls),{f'http://{ip}:20227/status' for ip in MODEL.NODES.values()})
        self.assertEqual(len(self.entities),2)
        uv,led=self.entities
        self.assertTrue(uv.available);self.assertTrue(uv.is_on)
        self.assertTrue(led.available);self.assertFalse(led.is_on)
        self.assertEqual(uv.suggested_object_id,'aquarium_uv')
        renamed=self.switch.SmartDevicesSwitch(uv.coordinator,dict(INVENTORY[0],name='Renamed'), 'power')
        self.assertEqual(renamed._attr_unique_id,uv._attr_unique_id)
        self.assertEqual(renamed.suggested_object_id,uv.suggested_object_id)
        count=len(self.urls)
        for entity in self.entities:
            for command in (entity.async_turn_on,entity.async_turn_off):
                with self.assertRaisesRegex(Exception,'writes_disabled'):await command()
        self.assertEqual(len(self.urls),count)
        coordinator=self.hass.data['desk_smart_devices']
        # Owner moves independently to node 3; node 1 now reports only cached peer state.
        self.responses['http://10.10.10.11:20227/status']=body(row('aquarium_uv','deskb3x',False))
        self.responses['http://10.10.10.13:20227/status']=body(row('aquarium_uv','deskb3x',False))
        await coordinator.async_refresh();self.assertFalse(uv.is_on)
        self.responses.clear();await coordinator.async_refresh()
        self.assertFalse(uv.available);self.assertIsNone(uv.is_on)

    async def test_start_all_offline_recovery_and_stale_observation(self):
        coordinator=self.component.SmartDevicesCoordinator(self.hass,INVENTORY)
        entity=self.switch.SmartDevicesSwitch(coordinator,INVENTORY[0],'power')
        await coordinator.async_refresh();self.assertIsNone(entity.is_on)
        self.responses['http://10.10.10.12:20227/status']=body(row('aquarium_uv','deskb2x'))
        await coordinator.async_refresh();self.assertTrue(entity.is_on)
        coordinator.received_at=time.monotonic()-16
        self.assertFalse(entity.available);self.assertIsNone(entity.is_on)
        self.responses['http://10.10.10.12:20227/status']['devices'][0]['observed_at']=time.time()-16
        await coordinator.async_refresh();self.assertFalse(entity.available)

    async def test_invalid_json_oversize_and_cancel(self):
        coordinator=self.component.SmartDevicesCoordinator(self.hass,INVENTORY)
        self.responses['http://10.10.10.11:20227/status']={'devices':'x'*65537}
        node,value=await coordinator.endpoint('deskb1x','10.10.10.11');self.assertIsNone(value)
        self.responses['http://10.10.10.11:20227/status']=asyncio.CancelledError()
        # Cancellation is never swallowed by a generic transport exception handler.
        with patch.object(self.session,'get',side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):await coordinator.endpoint('deskb1x','10.10.10.11')

    async def test_schedule_sensors_vietnam_next_channels_pulse_color_and_staleness(self):
        from datetime import datetime,timezone
        devices=MODEL.catalog(dict(version=1,devices=[
            dict(id='dosing',area='aquarium',capabilities={f'channel_{i}':dict(platform='switch',kind='boolean') for i in range(1,5)}),
            dict(id='bar_light',area='aquarium',capabilities={'power':dict(platform='light',kind='light')})]))
        now=time.time()
        metadata={f'channel_{i}':dict(pulse='on',pulse_width_ms=4000) for i in range(1,5)}
        metadata['channel_1'].update(schedule_status='cloud',schedule_updated_at=now,timers_scope='device',
            timers=[dict(type='repeat',at='0 2 * * *',repeat='cron',timezone='UTC',enabled=True,action='on',channel='channel_2')])
        raw=[dict(device='dosing',area='aquarium',owner='deskb2x',generation='b'*32,available=True,state='available',
            observed_at=now,observed={f'channel_{i}':False for i in range(1,5)},metadata=metadata),
            dict(device='bar_light',area='aquarium',owner='deskb1x',generation='a'*32,available=True,state='available',
            observed_at=now,observed={'power':dict(on=True,rgb=[168,149,131],white=0)},
            metadata={'power':dict(schedule_status='local_fields',timers=[])})]
        responses={r['owner']:dict(write_enabled=False,devices=[r]) for r in raw}
        data=MODEL.select(devices,responses,now)
        coordinator=types.SimpleNamespace(data=data,devices=devices,last_update_success=True,received_at=time.monotonic())
        self.hass.data[self.component.DOMAIN]=coordinator
        sensor=load('smart_devices_ha_fixture.sensor',COMPONENT/'sensor.py')
        entities=[];await sensor.async_setup_entry(self.hass,self.entry,entities.extend)
        indexed={e.entity_id:e for e in entities}
        self.assertEqual(set(indexed),{'sensor.dosing_next_schedule','sensor.dosing_pulse','sensor.bar_light_next_schedule','sensor.bar_light_color'})
        schedule=indexed['sensor.dosing_next_schedule']
        self.assertEqual(schedule.native_value,'09:00 on Channel 2')
        self.assertEqual(schedule.extra_state_attributes['display_timezone'],'Asia/Ho_Chi_Minh')
        self.assertEqual(schedule.extra_state_attributes['timers'][0]['channel'],'channel_2')
        self.assertEqual(indexed['sensor.dosing_pulse'].native_value,4)
        self.assertEqual(indexed['sensor.bar_light_color'].native_value,'#A89583')
        # Distinct channel pulse widths cannot be represented by one misleading value.
        coordinator.data[('dosing','channel_2')]['metadata']['pulse_width_ms']=5000
        self.assertIsNone(indexed['sensor.dosing_pulse'].native_value)
        self.assertEqual(indexed['sensor.dosing_pulse'].extra_state_attributes['channel_2'],5)
        coordinator.data[('dosing','channel_1')]['metadata']['schedule_updated_at']=now-631
        self.assertIsNone(schedule.native_value)
        coordinator.data[('dosing','channel_1')]['metadata']={'schedule_status':'cloud_auth_expired'}
        self.assertIsNone(schedule.native_value);self.assertTrue(schedule.available)
        self.assertEqual(schedule.extra_state_attributes['schedule_status'],'cloud_auth_expired')
        coordinator.received_at=time.monotonic()-16
        self.assertFalse(schedule.available);self.assertIsNone(indexed['sensor.bar_light_color'].native_value)

    async def test_next_schedule_dates_cron_weekdays_disabled_and_unknown(self):
        from datetime import datetime,timezone
        now=datetime(2026,12,3,0,0,tzinfo=timezone.utc)  # Thursday, 07:00 Vietnam.
        def next_(at,repeat,**extra):
            return MODEL.next_schedule([dict(at=at,repeat=repeat,action='off',enabled=True,**extra)],now)
        self.assertEqual(next_('21:00','daily'),'21:00 off')
        self.assertEqual(next_('20:00','Mon,Tue,Wed,Thu,Fri'),'20:00 off')
        self.assertEqual(next_('0 2 * * *','cron',timezone='UTC'),'09:00 off')
        self.assertEqual(next_('30 9 * * 1-5','cron'),'09:30 off')
        self.assertEqual(next_('2026-12-03T03:00:00Z','none'),'10:00 off')
        self.assertIsNone(next_('2020-01-01 03:00','none'))
        for repeat in ('none','unsupported_calendar','0000000'):
            self.assertIsNone(next_('21:00',repeat))
        self.assertIsNone(next_('61 24 * * *','cron'))
        self.assertIsNone(next_('0 7 * * *','cron',timezone='Invalid/Zone'))
        self.assertIsNone(MODEL.next_schedule([dict(type='on',at='21:00',repeat='daily',enabled=False)],now))
        timer=[dict(at='21:00',repeat='daily',action='on',enabled=True,channel='channel_2')]
        self.assertEqual(MODEL.next_schedule(timer,now,device=dict(labels={'channel_2':'Water change'})),'21:00 on Water change')
        self.assertEqual(MODEL.next_schedule(timer,now,device=dict(labels={})),'21:00 on Channel 2')
        light=[dict(type='color',at='21:00',repeat='daily',action='on',enabled=True,color='#FFFFFF',brightness=60),
               dict(type='off',at='22:00',repeat='daily',action='off',enabled=True)]
        self.assertEqual(MODEL.next_schedule(light,now),'21:00 on 60%')
        self.assertEqual(MODEL.next_schedule(light[1:],now),'22:00 off')
