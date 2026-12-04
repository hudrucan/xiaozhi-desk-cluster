"""Power-only synthetic wires, signed fake NATS and ownership failure tests."""
import asyncio
import base64
import copy
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import socket
import struct
import sys
import time
import types
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'roles/desk_smart_devices/files'),str(ROOT/'roles/desk_homeassistant/files')]
from lease import clock
from protocol import pack,unpack
from driver import Capability
from worker import Worker,PREFIX
from aquarium_submit import AquariumSubmit
from toggle_rpc import ToggleRPC
from toggle_contract import schedules
import test_drivers as fixtures
import ewelink_driver as ew
import magic_home_driver as magic
import miio_driver as miio
import smart_devices_api as api
import install_nats

KEY='toggle-synthetic-'+'x'*32
GEN='a'*32

class Driver:
    capabilities={'power':Capability('switch','boolean',True),'channel_1':Capability('switch','boolean',True),
                  'power_w':Capability('sensor','number',False)}
    def __init__(self):self.value=False;self.sent=[];self.fail=False;self.after=lambda:None;self.reads=0
    def read(self,cap,budget):budget();self.reads+=1;return self.value
    def write(self,cap,value,budget,operation_id):
        budget();self.sent.append((cap,value));self.value=value;self.after()
        if self.fail:raise TimeoutError('ACK lost')


def authority():return types.SimpleNamespace(generation=GEN,until=clock()+10,owned=lambda:True)
def request(**updates):
    return dict(dict(device='uv',generation=GEN,request_id='b'*32,capability='power',value=True,deadline=time.time()+2),**updates)

class Boundary(unittest.TestCase):
    def setUp(self):
        self.driver=Driver();self.a=authority();self.worker=Worker('uv',self.driver,self.a,write_enabled=True)
    def execute(self,**updates):return self.worker.execute(dict(request(**updates),action='set'),clock()+2)
    def test_power_only_readback_and_last_value_is_not_optimistic(self):
        self.assertEqual(self.execute()['state'],'confirmed');self.assertEqual(self.worker.status()['observed'],{'power':True})
        self.driver.fail=True
        read = self.driver.read
        self.driver.read = lambda cap, budget: (_ for _ in ()).throw(TimeoutError('Read unavailable'))
        self.assertEqual(self.execute(value=False)['state'],'unknown')
        self.assertEqual(self.driver.sent,[('power',True),('power',False)])
        self.assertEqual(self.worker.status()['observed'], {'power': True})
        self.driver.read = read
        self.worker.execute(dict(action='get',capability='power',generation=GEN),clock()+2)
        self.assertEqual(self.worker.status()['observed'],{'power':False});self.assertEqual(len(self.driver.sent),2)

    def test_dosing_retry_after_read_failure_and_old_sample(self):
        self.driver.capabilities = {'channel_3': Capability('switch', 'boolean', True)}
        get = dict(action='get', capability='channel_3', generation=GEN)
        self.worker.execute(get, clock()+2)
        samples = iter([TimeoutError('Transient read failure'), False, True])
        resets = []
        self.driver.begin_poll = lambda: resets.append(self.worker.status()['observed']['channel_3'])

        def read(cap, budget):
            budget()
            self.assertEqual(cap, 'channel_3')
            value = next(samples)
            if isinstance(value, Exception):
                raise value
            return value

        self.driver.read = read
        self.assertEqual(self.execute(capability='channel_3'),
                         dict(state='confirmed', observed={'channel_3': True}))
        self.assertEqual(self.driver.sent, [('channel_3', True)])
        self.assertEqual(resets, [False, False, False])
        self.assertEqual(self.worker.status()['observed'], {'channel_3': True})

    def test_lost_ack_can_be_confirmed_by_a_fresh_read(self):
        self.driver.fail = True
        self.assertEqual(self.execute(), dict(state='confirmed', observed={'power': True}))
        self.assertEqual(self.driver.sent, [('power', True)])

    def test_readback_retry_stops_before_deadline_and_old_state_expires(self):
        now = [100.]
        self.a.until = 130.
        self.worker.clock = lambda: now[0]
        get = dict(action='get', capability='power', generation=GEN)
        self.worker.execute(get, 102)

        def read(cap, budget):
            budget()
            self.driver.reads += 1
            now[0] = 100.95
            raise TimeoutError()

        self.driver.read = read
        result = self.worker.execute(dict(request(), action='set'), 101)
        self.assertEqual(result['state'], 'unknown')
        self.assertEqual(self.driver.reads, 2)  # The initial get and one read-back.
        self.assertEqual(self.driver.sent, [('power', True)])
        self.assertEqual(self.worker.status()['observed'], {'power': False})
        now[0] = 115.
        self.assertEqual(self.worker.status()['observed'], {})
    def test_all_other_capabilities_values_and_disabled_flags_fail_before_io(self):
        for cap in ('schedule','timer','pulse','startup','countdown','config','power_w','channel_0','channel_5'):
            self.assertEqual(self.execute(capability=cap)['state'],'rejected')
        for value in (1,'on',None,{}, {'on':True},{'power':True}):self.assertEqual(self.execute(value=value)['state'],'rejected')
        self.assertEqual(self.execute(pulse='on')['state'],'rejected')
        self.worker.write_enabled=False;self.assertEqual(self.execute()['state'],'writes_disabled')
        self.assertEqual(self.driver.sent,[])
    def test_owner_generation_drain_deadline_and_loss_during_dispatch(self):
        for change in ('standby','drain','generation','expiry','ineligible'):
            self.a=authority();self.worker.authority=self.a;self.worker.draining=False
            if change=='standby':self.a.owned=lambda:False
            if change=='drain':self.worker.draining=True
            if change=='generation':self.a.generation='c'*32
            if change=='ineligible':self.a.eligible=lambda:False
            if change=='expiry':self.a.until=clock()
            self.assertEqual(self.execute()['state'],'unknown')
        self.assertFalse(self.driver.sent)
        self.worker.draining=False;self.worker.authority=authority()
        self.driver.after=lambda:setattr(self.worker.authority,'until',0)
        self.assertEqual(self.execute()['state'],'unknown');self.assertEqual(len(self.driver.sent),1);self.assertEqual(self.driver.reads,0)
    def test_mismatch_publishes_observed_value_not_requested_value(self):
        self.driver.after=lambda:setattr(self.driver,'value',False)
        self.assertEqual(self.execute(),dict(state='mismatch',observed={'power':False}))
    def test_schedules_projection_never_leaks_unknown_fields(self):
        out=schedules(dict(pulse='on',pulse_width_ms=4000,startup='stay',local_key='private',
            timers=[dict(type='repeat',enabled=1,at='0 7 * * *',devicekey='private')]))
        self.assertEqual(out,dict(pulse='on',pulse_width_ms=4000,startup='stay',timers=[dict(type='repeat',at='0 7 * * *',enabled=True)],timers_scope='device',schedule_status='local_fields'))
        self.assertEqual(schedules({'unreviewed':'private'}),{'schedule_status':'not_available_local'})
    def test_timer_scope_empty_unknown_and_size_are_explicit(self):
        self.assertEqual(schedules({})['schedule_status'],'not_available_local')
        self.assertEqual(schedules({'timers':[]}),{'timers':[],'timers_scope':'device','schedule_status':'local_fields'})
        value=schedules({'timers':[{'enabled':True,'at':'1'*96,'repeat':'2'*96,'type':'repeat','token':'private'}]*1000})
        self.assertEqual(value['timers_scope'],'device');self.assertTrue(value['timers_truncated'])
        self.assertLess(len(json.dumps(value)),3500);self.assertNotIn('private',json.dumps(value))


class Wires(unittest.TestCase):
    def test_miio_driver_single_exact_property_and_rejects_other_fields(self):
        calls=[]
        with patch('miio_driver.MiioClient') as client:
            d=miio.MiioPlug(dict(model='cuco.plug.cp1',ip='127.0.0.1',did=123),{'token':'0'*32})
            client.return_value.call.side_effect=TimeoutError()
            with self.assertRaises(TimeoutError):d.write('power',True,lambda:2,'id')
            self.assertEqual(client.return_value.call.call_args.args[:2],('set_properties',True))
            self.assertEqual(client.return_value.call.call_count,1)
            with self.assertRaises(ValueError):d.write('timer',True,lambda:2,'id')
            with self.assertRaises(ValueError):d.write('power',1,lambda:2,'id')
            self.assertEqual(client.return_value.call.call_count,1)
    def test_magic_one_on_or_off_packet_no_retry_on_timeout(self):
        for state,expected in [(True,'71230fa3'),(False,'71240fa4')]:
            wire=fixtures.Wire([],5577);d=magic.MagicHome(dict(model='AK001-ZJ21413',ip='127.0.0.1'),{})
            with patch('magic_home_driver.socket.socket',return_value=wire):d.write('power',state,lambda:2,'id')
            self.assertEqual([p.hex() for p in wire.sent],[expected])
            def lost(raw):wire.sent.append(raw);raise socket.timeout()
            wire.sent=[];wire.sendall=lost
            with patch('magic_home_driver.socket.socket',return_value=wire),self.assertRaises(socket.timeout):d.write('power',state,lambda:2,'id')
            self.assertEqual(len(wire.sent),1)
    def test_ewelink_one_outlet_no_pulse_width_or_config_even_on_loss(self):
        calls=[]
        class HTTP:
            def __init__(self,ip,port,timeout):assert (ip,port)==('127.0.0.1',8081)
            def request(self,method,path,body,headers):
                envelope=json.loads(body);data=ew.decrypt(envelope,'synthetic','synthetic0')
                calls.append((method,path,data));raise socket.timeout()
            def close(self):pass
        d=ew.EWeLink(dict(model='CK-BL602-4SW-HS',deviceid='synthetic0',ip='127.0.0.1'),dict(deviceid='synthetic0',devicekey='synthetic'))
        with patch('ewelink_driver.http.client.HTTPConnection',HTTP),self.assertRaises(socket.timeout):d.write('channel_2',True,lambda:2,'id')
        self.assertEqual(calls,[('POST','/zeroconf/switches',{'switches':[{'outlet':1,'switch':'on'}]})])
    def test_tuya33_and_35_only_dp1_single_control_packet(self):
        import tuya_driver as tuya
        f=fixtures.Drivers()
        for version in ('3.3','3.5'):
            local=b'L'*16;remote=b'Z'*16;key=fixtures.KEY
            session=fixtures.AESGCM(key).encrypt(local[:12],bytes(a^b for a,b in zip(local,remote)),None)[:16]
            wire=fixtures.Wire([f.reply35(4,remote+hmac.digest(key,local,'sha256'),key)] if version=='3.5' else [],6668)
            d=f.tuya(version)
            with patch('tuya_driver.os.urandom',side_effect=lambda n:local if n==16 else b'N'*n),patch('tuya_driver.socket.socket',return_value=wire),self.assertRaises(socket.timeout):
                d.write('power',True,lambda:2,'id')
            if version=='3.3':
                self.assertEqual(len(wire.sent),1);packet=wire.sent[0];self.assertEqual(struct.unpack('>I',packet[8:12])[0],7)
                raw=fixtures.cipher_ecb(packet[31:-8],decrypt=True)
            else:
                self.assertEqual(len(wire.sent),3);packet=wire.sent[-1];self.assertEqual(struct.unpack('>I',packet[10:14])[0],13)
                raw=fixtures.AESGCM(session).decrypt(packet[18:30],packet[30:-4],packet[4:18])[15:]
            value=json.loads(raw);self.assertEqual(value.get('dps',value.get('data',{}).get('dps')),{'1':True})

class RPC(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.driver=Driver();self.a=authority();self.worker=Worker('uv',self.driver,self.a,write_enabled=True)
        self.server=ToggleRPC(dict(node='deskb2x',write_enabled=True,set_key=KEY),{'uv':types.SimpleNamespace(worker=self.worker)})
    async def test_duplicate_conflict_and_extra_fields_do_not_resend(self):
        req=request();self.assertEqual((await self.server.submit(req,'deskb1x'))['state'],'confirmed')
        self.assertEqual((await self.server.submit(req,'deskb1x'))['state'],'confirmed');self.assertEqual(len(self.driver.sent),1)
        for bad in [dict(req,value=False),dict(req,request_id='c'*32,pulse='on'),dict(req,request_id='d'*32,capability='timer')]:
            with self.assertRaises(ValueError):await self.server.submit(bad,'deskb1x')
        self.assertEqual(len(self.driver.sent),1)
    async def test_signed_new_subject_only_with_exact_reply_and_no_replay(self):
        sent=[]
        async def publish(subject,data):sent.append((subject,data))
        bus=types.SimpleNamespace(publish=publish)
        data=dict(sender='deskb1x',recipient='deskb2x',id='e'*32,at=time.time(),action='set',value=request())
        msg=types.SimpleNamespace(subject=PREFIX+'.set.deskb2x',reply=PREFIX+'.set_reply.deskb1x.'+'e'*32,data=pack(data,KEY))
        for broken in [dict(subject=PREFIX+'.control.deskb2x'),dict(reply='arbitrary'),dict(data=pack(data,'voter-key'*8))]:
            await self.server.received(types.SimpleNamespace(**dict(vars(msg),**broken)),bus)
        self.assertFalse(self.driver.sent)
        await self.server.received(msg,bus);await self.server.received(msg,bus)
        self.assertEqual(len(sent),1);self.assertEqual(unpack(sent[0][1],KEY)['value']['state'],'confirmed');self.assertEqual(len(self.driver.sent),1)
    async def test_real_root_bridge_to_signed_fake_nats_and_owner_guard(self):
        parent=self;published=[];callback=None
        class Bus:
            async def subscribe(self,subject,cb):self.reply=subject;self.cb=cb
            async def flush(self,**kw):pass
            async def publish(self,subject,data,reply=None):
                if reply:
                    published.append(subject)
                    await parent.server.received(types.SimpleNamespace(subject=subject,data=data,reply=reply),self)
                else:await self.cb(types.SimpleNamespace(subject=subject,data=data))
            async def close(self):pass
        async def connect(**kw):self.assertFalse(kw['allow_reconnect']);return Bus()
        agent=types.SimpleNamespace(node='deskb1x',generation='f'*32,owned=lambda:True,ready=True,phase='active',op=None,until=clock()+10)
        config=dict(node=agent.node,key=KEY,servers=['nats://10.10.10.11:4222'],nats={'user':'synthetic','password':'synthetic'})
        value={k:v for k,v in request().items() if k!='deadline'};value['node']='deskb2x'
        self.assertEqual((await api.toggle(agent,value,connect,config))['state'],'confirmed')
        self.assertEqual(published,[PREFIX+'.set.deskb2x'])
        agent.ready=False
        with self.assertRaises(ValueError):await api.toggle(agent,value,connect,config)
        self.assertEqual(len(published),1)
    async def test_core_loss_before_publish_and_lost_ack_never_retry(self):
        sent=[];agent=types.SimpleNamespace(node='deskb1x',generation='f'*32,owned=lambda:True,
            ready=True,phase='active',op=None,until=clock()+10)
        class Bus:
            async def subscribe(self,*a,**kw):pass
            async def flush(self,**kw):pass
            async def publish(self,*a,**kw):sent.append(a[0])
            async def close(self):pass
        async def changed(**kw):agent.generation='e'*32;return Bus()
        config=dict(node=agent.node,key=KEY,servers=['nats://10.10.10.11:4222'],nats={'user':'synthetic','password':'synthetic'})
        value={k:v for k,v in request().items() if k!='deadline'};value['node']='deskb2x'
        with self.assertRaises(ValueError):await api.toggle(agent,value,changed,config)
        self.assertEqual(sent,[])
        async def connect(**kw):return Bus()
        with patch('smart_devices_api.asyncio.wait_for',side_effect=TimeoutError()):
            self.assertEqual((await api.toggle(agent,value,connect,config))['state'],'unknown')
        self.assertEqual(sent,[PREFIX+'.set.deskb2x'])

    async def test_ha_acl_exact_publish_never_lease_or_config(self):
        users={n:dict(user='worker-'+n,password='synthetic') for n in install_nats.NODES}
        ha={n:dict(user='ha-'+n,password='synthetic') for n in install_nats.NODES}
        config=install_nats.candidate('authorization {\n  users: [\n  ]\n}\n',{'workers':users,'ha':ha})
        records=[json.loads(l) for l in config.splitlines() if l.strip().startswith('{')]
        for row in records:
            if row['user'].startswith('ha-'):
                self.assertEqual(set(row['permissions']['publish']['allow']),{PREFIX+'.set.'+n for n in install_nats.NODES})
                self.assertNotIn('*',''.join(row['permissions']['publish']['allow']))
                self.assertEqual(row['permissions']['subscribe']['allow'],[PREFIX+'.set_reply.'+row['user'][3:]+'.*'])
            else:
                node = row['user'].removeprefix('worker-')
                self.assertEqual(set(row['permissions']['publish']['allow']), {
                    PREFIX+'.control.*', PREFIX+'.reply.*.*', PREFIX+'.set_reply.*.*',
                    *(PREFIX+'.set.'+n for n in install_nats.NODES),
                    *(PREFIX+'.set_reply.'+n+'.aquarium.*' for n in install_nats.NODES),
                })
                self.assertEqual(set(row['permissions']['subscribe']['allow']), {
                    PREFIX+'.control.'+node, PREFIX+'.reply.'+node+'.*',
                    PREFIX+'.set.'+node, PREFIX+'.set_reply.'+node+'.aquarium.*',
                })


class AquariumRPC(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.driver = Driver()
        self.worker = Worker('aquarium_uv', self.driver, authority(), write_enabled=True)
        self.owner = dict(owner='deskb2x', generation=GEN, available=True, observed={'power': False})
        self.controller = types.SimpleNamespace(area='aquarium', stopping=False, worker=self.worker,
                                                public=lambda: self.owner.copy())
        self.controllers = {'aquarium_uv': self.controller}
        self.config = dict(node='deskb1x', write_enabled=True, set_key=KEY, servers=['nats://fake:4222'],
                           nats={'user': 'synthetic', 'password': 'synthetic'})
        self.server = ToggleRPC(dict(self.config, node='deskb2x'), self.controllers)
        self.sent = []
        self.on_flush = lambda: None
        self.drop_reply = False
        self.before_reply = lambda: None
        fixture = self

        class Bus:
            async def subscribe(self, subject, cb, **limits):
                self.reply = subject
                self.callback = cb

            async def flush(self, **kwargs):
                fixture.on_flush()

            async def publish(self, subject, data, reply=None):
                msg = types.SimpleNamespace(subject=subject, data=data, reply=reply)
                if reply:
                    fixture.sent.append(msg)
                    await fixture.server.received(msg, self)
                elif not fixture.drop_reply:
                    fixture.assertEqual(subject, self.reply)
                    fixture.before_reply()
                    await self.callback(msg)

            async def close(self):
                pass

        async def connect(**kwargs):
            self.assertFalse(kwargs['allow_reconnect'])
            return Bus()

        self.bridge = AquariumSubmit(self.config, self.controllers, connect)

    async def test_status_publishes_fresh_observation_before_signed_confirmation(self):
        import io
        from service import Metadata

        metadata = Metadata()
        self.worker.observations['power'] = dict(generation=GEN, at=clock(),
                                                observed_at=time.time()-1, value=False)
        self.controller.node = 'deskb2x'
        self.controller.public = lambda: dict(self.worker.status(), owner='deskb2x')
        metadata.update(self.controllers)
        self.server.refresh_status = lambda: metadata.update(self.controllers)

        def status():
            handler = types.SimpleNamespace(path='/status', wfile=io.BytesIO(),
                send_response=lambda code: self.assertEqual(code, 200),
                send_header=lambda *args: None, end_headers=lambda: None)
            metadata.handler().do_GET(handler)
            return json.loads(handler.wfile.getvalue())['devices'][0]

        initial = status()
        self.assertIs(initial['observed']['power'], False)

        def check_status():
            row = status()
            self.assertIs(row['observed']['power'], True)
            self.assertGreater(row['observed_at'], initial['observed_at'])
            self.assertEqual(row['observed_at_by_capability']['power'], row['observed_at'])

        self.before_reply = check_status
        response = await self.bridge.submit(dict(device='aquarium_uv', on=True))
        self.assertEqual(response, dict(state='confirmed', on=True))
        self.assertEqual(len(self.driver.sent), 1)

    async def test_aquarium_submission_uses_signed_owner_rpc_and_device_read_back(self):
        for on in [True, False]:
            result = await self.bridge.submit(dict(device='aquarium_uv', on=on))
            self.assertEqual(result, dict(state='confirmed', on=on))
            msg = self.sent[-1]
            envelope = unpack(msg.data, KEY)
            self.assertEqual(msg.subject, PREFIX+'.set.deskb2x')
            self.assertEqual(msg.reply, PREFIX+'.set_reply.deskb1x.aquarium.'+envelope['id'])
            self.assertEqual(envelope['value']['generation'], GEN)
            self.assertIs(envelope['value']['value'], on)
        self.assertEqual(len(self.sent), 2)
        self.assertNotEqual(self.sent[0].reply, self.sent[1].reply)
        self.assertEqual(self.driver.sent, [('power', True), ('power', False)])
        self.assertEqual(self.driver.reads, 2)

    async def test_rejected_before_publish_and_when_owner_changes_during_connect(self):
        for invalid in [dict(device='aquarium_uv', on=True, channel=None),
                        dict(device='aquarium_uv', on=True, brightness=90),
                        dict(device='aquarium_uv', on=1),
                        dict(device='dosing', channel='channel_5', on=True),
                        dict(device='printer_3d', on=True)]:
            with self.assertRaises(ValueError):
                await self.bridge.submit(invalid)
        value = dict(device='aquarium_uv', on=True)
        self.config['write_enabled'] = False
        self.assertEqual(await self.bridge.submit(value), {'state': 'writes_disabled'})
        self.config['write_enabled'] = True
        self.on_flush = lambda: self.owner.update(generation='c'*32)
        self.assertEqual(await self.bridge.submit(value), {'state': 'unavailable'})
        self.assertEqual(self.sent, [])
        self.assertEqual(self.driver.sent, [])

    async def test_owner_scope_mismatch_and_lost_reply_do_not_resend(self):
        value = dict(device='aquarium_uv', on=True)
        self.on_flush = lambda: setattr(self.controller, 'area', 'workshop')
        self.assertEqual(await self.bridge.submit(value), {'state': 'rejected'})
        self.assertEqual(self.driver.sent, [])
        self.controller.area = 'aquarium'
        self.on_flush = lambda: None
        self.driver.after = lambda: setattr(self.driver, 'value', False)
        self.assertEqual(await self.bridge.submit(value), {'state': 'mismatch'})
        self.drop_reply = True
        wait_for = asyncio.wait_for

        async def wait_now(future, timeout):
            return await wait_for(future, 0)

        with patch('aquarium_submit.asyncio.wait_for', side_effect=wait_now):
            with self.assertRaises(TimeoutError):
                await self.bridge.submit(value)
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.driver.sent, [('power', True), ('power', True)])
