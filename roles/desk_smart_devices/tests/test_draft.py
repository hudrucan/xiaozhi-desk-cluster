"""Offline ONLY: synthetic tokens, injected leases, UDP peer on 127.0.0.1."""
import asyncio
import hashlib
import json
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT/'roles/desk_smart_devices/files'), str(ROOT/'roles/desk_homeassistant/files')]
from driver import Capability, make_driver
from miio_client import MiioClient, HELLO, Uncertain
from miio_driver import MiioPlug
from worker import Worker, RPC
from protocol import pack, unpack
from lease import Lease, Unavailable, clock

TOKEN = '11'*16  # Synthetic fixture token; never read a user's private files.
DID = 123456
KEY = 'offline-smart devices-signing-key-00000000'
GEN = '1'*32
CORE = '2'*32


def crypt(data, decrypt=False):
    key = hashlib.md5(bytes.fromhex(TOKEN)).digest()
    iv = hashlib.md5(key+bytes.fromhex(TOKEN)).digest()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    if decrypt:
        ctx = cipher.decryptor();data = ctx.update(data)+ctx.finalize()
        pad = padding.PKCS7(128).unpadder()
        return pad.update(data)+pad.finalize()
    pad = padding.PKCS7(128).padder();data = pad.update(data)+pad.finalize()
    ctx = cipher.encryptor()
    return ctx.update(data)+ctx.finalize()


class Peer:
    def __init__(self, mode='normal'):
        self.mode, self.requests, self.hellos, self.errors = mode, [], 0, []
        self.power, self.done = False, threading.Event()
        self.sock = socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
        self.sock.bind(('127.0.0.1',0));self.sock.settimeout(.02)
        self.thread = threading.Thread(target=self.run,daemon=True);self.thread.start()

    def run(self):
        while not self.done.is_set():
            try:
                data,peer = self.sock.recvfrom(4097)
                assert peer[0]=='127.0.0.1'
                if data == HELLO:
                    self.hellos += 1
                    if self.mode=='hello_timeout' or self.mode=='hello_retry' and self.hellos==1:
                        continue
                    reply = struct.pack('!HHIII',0x2131,32,0,DID+(self.mode=='wrong_hello'),100)+b'\xff'*16
                else:
                    assert hashlib.md5(data[:16]+bytes.fromhex(TOKEN)+data[32:]).digest()==data[16:32]
                    assert struct.unpack('!HHIII',data[:16])==(0x2131,len(data),0,DID,101)
                    value = json.loads(crypt(data[32:],True));self.requests.append(value)
                    assert len(value['params'])==1
                    prop=value['params'][0];assert prop['did']=='x' and prop['siid']==2 and prop['piid']==1
                    write = value['method']=='set_properties'
                    assert value['method'] in ['get_properties','set_properties']
                    if write:
                        assert type(prop['value']) is bool
                        self.power=prop['value']
                        if self.mode=='write_timeout':continue
                    elif self.mode=='read_retry' and len(self.requests)==1:continue
                    row=dict(did='x',siid=2,piid=1,code=0)
                    if not write:row['value']=self.power
                    if self.mode=='bad_property':row['piid']=2
                    if self.mode=='error_code':row['code']=-1
                    if self.mode=='not_bool':row['value']='on'
                    body=dict(id=value['id']+(self.mode=='wrong_id'),result=[row])
                    if self.mode=='malformed':body['result']={}
                    cipher=crypt(json.dumps(body).encode())
                    head=struct.pack('!HHIII',0x2131,32+len(cipher),0,DID,102)
                    checksum=hashlib.md5(head+bytes.fromhex(TOKEN)+cipher).digest()
                    reply=head+checksum+cipher
                    if self.mode=='bad_checksum':reply=reply[:16]+bytes([reply[16]^1])+reply[17:]
                    if self.mode=='truncated':reply=reply[:-1]
                self.sock.sendto(reply,peer)
            except socket.timeout:
                continue
            except Exception as error:
                if not self.done.is_set():self.errors.append(type(error).__name__)

    def close(self):
        self.done.set();self.thread.join(timeout=1);self.sock.close()
        if self.errors:raise AssertionError(self.errors)

    def client(self):
        def factory(*args):
            # Every test client connect is confined to this one loopback fixture.
            class Guard(socket.socket):
                def connect(inner,address):
                    if address != self.sock.getsockname():raise AssertionError('Non-fixture endpoint')
                    return super().connect(address)
            return Guard(*args)
        return MiioClient('127.0.0.1',TOKEN,DID,port=self.sock.getsockname()[1],timeout=.03,socket_factory=factory)


class Wire(unittest.TestCase):
    def call(self, peer, method='get_properties',value=None,budget=None):
        deadline=clock()+2
        return peer.client().call(method,value,budget or (lambda: deadline-clock()))

    def test_encrypted_single_property_get_and_set(self):
        peer=Peer();self.addCleanup(peer.close)
        self.assertFalse(self.call(peer))
        self.call(peer,'set_properties',True);self.assertTrue(self.call(peer))
        self.assertEqual([p['method'] for p in peer.requests],['get_properties','set_properties','get_properties'])
        self.assertEqual(peer.hellos,3)

    def test_hello_and_read_retry_are_bounded(self):
        for mode,hellos,calls in [('hello_retry',2,1),('read_retry',1,2),('hello_timeout',3,0)]:
            with self.subTest(mode=mode):
                peer=Peer(mode)
                try:
                    if calls:self.assertFalse(self.call(peer))
                    else:
                        with self.assertRaises(TimeoutError):self.call(peer)
                    self.assertEqual((peer.hellos,len(peer.requests)),(hellos,calls))
                finally:peer.close()

    def test_write_timeout_is_not_retried(self):
        peer=Peer('write_timeout');self.addCleanup(peer.close)
        with self.assertRaises(Uncertain):self.call(peer,'set_properties',True)
        self.assertEqual(len(peer.requests),1);self.assertTrue(peer.power)

    def test_wire_integrity_identity_and_shape_fail_closed(self):
        for mode in ['wrong_hello','bad_checksum','wrong_id','bad_property','error_code','not_bool','truncated','malformed']:
            with self.subTest(mode=mode):
                peer=Peer(mode)
                try:
                    with self.assertRaises(ValueError):self.call(peer)
                finally:peer.close()

    def test_no_packet_after_ownership_budget_is_lost(self):
        peer=Peer('hello_retry');self.addCleanup(peer.close)
        def budget():
            if peer.hellos:raise PermissionError('expired')
            return .03
        with self.assertRaises(PermissionError):self.call(peer,budget=budget)
        self.assertEqual(peer.hellos,1);self.assertFalse(peer.requests)

    def test_actual_miio_driver_factory_and_model_scope(self):
        peer=Peer();self.addCleanup(peer.close)
        declaration=dict(driver='miio',model='cuco.plug.cp1',ip='127.0.0.1',did=DID)
        driver=make_driver(declaration,dict(token=TOKEN));driver.client=peer.client()
        budget=lambda:1.
        self.assertEqual(set(driver.capabilities),{'power'})
        with self.assertRaisesRegex(PermissionError,'writes_disabled'):
            driver.write('power',True,budget,'9'*32)
        self.assertFalse(driver.read('power',budget))
        self.assertEqual([r['method'] for r in peer.requests],['get_properties'])
        with self.assertRaises(ValueError):driver.read('watts',budget)
        with self.assertRaises(ValueError):make_driver(dict(declaration,model='other'),dict(token=TOKEN))

    def test_no_arbitrary_methods_or_values(self):
        peer=Peer();self.addCleanup(peer.close)
        for method,value in [('get_prop',None),('set_properties',1),('get_properties',{})]:
            with self.assertRaises(ValueError):self.call(peer,method,value)
        self.assertEqual(peer.hellos,0)


class Authority:
    generation=GEN
    until=100.
    active=True
    def owned(self):return self.active


class FakeDriver:
    capabilities={'power':Capability('switch','boolean',True),'temperature':Capability('sensor','number',unit='°C')}
    def __init__(self):self.power=False;self.writes=[];self.fail=False;self.after_write=lambda:None
    def read(self,cap,budget):
        budget()
        if self.fail:raise TimeoutError()
        return self.power if cap=='power' else 25.
    def write(self,cap,value,budget,operation_id):
        budget();self.writes.append(value);self.power=value;self.after_write()


class Logic(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now=20.;self.auth=Authority();self.driver=FakeDriver();self.admitted=True
        self.worker=Worker('uv',self.driver,self.auth,lambda:self.now)
        self.rpc=RPC('deskb1x',{'uv':self.worker},KEY,lambda node,gen:self.admitted and node=='deskb2x' and gen==CORE,monotonic=lambda:self.now)

    async def asyncTearDown(self):
        await asyncio.gather(*self.rpc.tasks)

    async def request(self,action='get',value=None,**changes):
        envelope=dict(sender='deskb2x',recipient='deskb1x',id=__import__('uuid').uuid4().hex,
                      at=time.time(),core_generation=CORE,action=action,value=value or {})
        envelope.update(changes)
        raw=await self.rpc.handle(pack(envelope,KEY),'desk.ha.smart_devices.control.deskb1x','desk.ha.smart_devices.reply.deskb2x.'+envelope['id'])
        return unpack(raw,KEY)

    def command(self,**changes):
        request=dict(device='uv',generation=GEN,request_id='3'*32,capability='power',deadline=time.time()+5)
        request.update(changes);return request

    async def finish(self):await asyncio.gather(*list(self.rpc.tasks))

    async def test_ack_is_pending_and_state_requires_readback(self):
        value=self.command();reply=await self.request(value=value)
        self.assertEqual(reply['value']['state'],'pending')
        await self.finish()
        status=(await self.request('status',dict(device='uv',request_id=value['request_id'])))['value']
        self.assertEqual(status['receipt'],dict(state='confirmed',observed={'power':False}))
        self.assertTrue(status['availability']['power']);self.assertFalse(status['availability']['temperature'])
        self.assertNotIn('token',json.dumps(status));self.assertEqual(status['capabilities']['power']['platform'],'switch')

    async def test_duplicate_and_conflicting_business_identity(self):
        value=self.command();await self.request(value=value);await self.finish()
        self.assertEqual((await self.request(value=value))['value']['state'],'confirmed')
        self.assertFalse((await self.request(value=dict(value,capability='temperature')))['ok'])
        self.assertEqual(self.driver.writes,[])

    async def test_old_owner_expiry_standby_and_core_admission(self):
        for change in ['standby','expiry','generation','core']:
            with self.subTest(change=change):
                self.auth.active=change!='standby';self.auth.until=20. if change=='expiry' else 100.
                self.auth.generation='4'*32 if change=='generation' else GEN;self.admitted=change!='core'
                self.assertFalse((await self.request(value=self.command()))['ok'])
        self.assertFalse(self.driver.writes)

    async def test_authority_loss_between_ack_and_readback_is_unknown(self):
        original=self.driver.read
        def lose(cap,budget):
            value=original(cap,budget);self.auth.generation='4'*32;return value
        self.driver.read=lose
        value=self.command();await self.request(value=value);await self.finish()
        result=(await self.request('status',dict(device='uv',request_id=value['request_id'])))['value']
        self.assertEqual(result['receipt']['state'],'unknown');self.assertFalse(result['available'])
        self.assertEqual(self.driver.writes,[])

    async def test_expired_or_invalid_input_never_starts_io(self):
        for changes in [dict(deadline=time.time()-1),dict(value=1),dict(capability='missing'),dict(method='get_prop')]:
            self.assertFalse((await self.request(value=self.command(**changes)))['ok'])
        self.assertFalse(self.driver.writes)

    async def test_uncertain_result_not_optimistic_and_duplicate_not_replayed(self):
        self.driver.fail=True;value=self.command();await self.request(value=value);await self.finish()
        self.assertEqual((await self.request(value=value))['value']['state'],'unknown')
        self.assertFalse(self.worker.status()['available']);self.assertEqual(self.driver.writes,[])

    async def test_core_loss_after_enqueue_prevents_any_device_write(self):
        await self.request(value=self.command())
        self.admitted=False
        await self.finish()
        self.assertFalse(self.driver.writes)

    async def test_busy_lane_has_no_io(self):
        self.worker.lock.acquire()
        try:
            await self.request(value=self.command());await self.finish()
            result=(await self.request('status',dict(device='uv',request_id='3'*32)))['value']['receipt']
            self.assertEqual(result['state'],'busy');self.assertFalse(self.driver.writes)
        finally:self.worker.lock.release()

    async def test_capabilities_allow_future_driver_without_worker_change(self):
        class Lamp(FakeDriver):
            capabilities={'level':Capability('light','light',True)}
            def read(self,cap,budget):budget();return dict(on=True,brightness=128)
            def write(self,cap,value,budget,operation_id):budget();self.writes.append(value)
        self.worker.driver=Lamp()
        await self.request(value=self.command(capability='level'))
        await self.finish();status=self.worker.status()
        self.assertEqual(status['capabilities']['level']['platform'],'light')
        self.assertEqual(status['observed']['level']['brightness'],128)

    async def test_all_writes_disabled_before_admission_and_at_worker_boundary(self):
        for capability,value in [('power',True),('feed',None)]:
            reply=await self.request('set',dict(self.command(),capability=capability,value=value),core_generation=None)
            self.assertFalse(reply['ok']);self.assertEqual(reply['value']['state'],'writes_disabled')
            self.assertEqual(self.worker.execute(dict(action='set'),self.now+1)['state'],'writes_disabled')
        self.assertFalse(self.driver.writes);self.assertFalse(self.rpc.tasks)

    async def test_drain_and_stale_observations(self):
        value=self.command();await self.request(value=value);await self.finish()
        self.now+=16;self.assertFalse(self.worker.status()['available'])
        await self.worker.drain()
        self.assertFalse((await self.request(value=self.command(request_id='5'*32)))['ok'])

    async def test_signature_subject_reply_replay_and_capacity(self):
        envelope=dict(sender='deskb2x',recipient='deskb1x',id='6'*32,at=time.time(),core_generation=CORE,action='status',value={'device':'uv'})
        raw=pack(envelope,KEY);subject='desk.ha.smart_devices.control.deskb1x';reply='desk.ha.smart_devices.reply.deskb2x.'+'6'*32
        self.assertIsNone(await self.rpc.handle(raw,subject,'wrong'))
        self.assertIsNone(await self.rpc.handle(raw,'wrong',reply))
        self.assertIsNone(await self.rpc.handle(pack(envelope,'wrong-key'),subject,reply))
        self.assertIsNotNone(await self.rpc.handle(raw,subject,reply))
        self.assertIsNone(await self.rpc.handle(raw,subject,reply))
        self.rpc.jobs={('deskb2x',str(i)):dict(state='done',at=self.now) for i in range(128)}
        self.assertFalse((await self.request(value=self.command()))['ok'])

    async def test_reused_lease_quarantine_and_conflicting_holder(self):
        with tempfile.TemporaryDirectory() as directory:
            voters=[Lease(Path(directory)/str(i),clock=lambda:self.now) for i in range(3)]
            with self.assertRaises(Unavailable):voters[0].grant([1,'deskb1x'],'deskb1x')
            self.now+=17
            for voter in voters[:2]:self.assertEqual(voter.grant([1,'deskb1x'],'deskb1x')['ttl'],15)
            with self.assertRaises(Unavailable):voters[0].grant([2,'deskb2x'],'deskb2x')
            restarted=Lease(Path(directory)/'0',clock=lambda:self.now)
            with self.assertRaises(Unavailable):restarted.grant([2,'deskb2x'],'deskb2x')


if __name__=='__main__':unittest.main()
