"""Synthetic wire peers only. Socket factories reject every unreviewed address."""
import asyncio
import base64
import binascii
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
from cryptography.hazmat.primitives.ciphers import Cipher,algorithms,modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import padding
ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'roles/desk_smart_devices/files'),str(ROOT/'roles/desk_homeassistant/files')]
from driver import make_driver,Capability
import tuya_driver as tuya
import ewelink_driver as ew
import magic_home_driver as magic
from service import poll_once,poll,validate
from worker import Worker
from test_service import config

KEY=b'0123456789abcdef'


def cipher_ecb(raw,key=KEY,decrypt=False):
    ctx=Cipher(algorithms.AES(key),modes.ECB()).decryptor() if decrypt else Cipher(algorithms.AES(key),modes.ECB()).encryptor()
    if decrypt:
        raw=ctx.update(raw)+ctx.finalize();p=padding.PKCS7(128).unpadder();return p.update(raw)+p.finalize()
    p=padding.PKCS7(128).padder();raw=p.update(raw)+p.finalize();return ctx.update(raw)+ctx.finalize()


class Wire:
    def __init__(self,replies,port):self.raw=bytearray(b''.join(replies));self.sent=[];self.port=port;self.closed=False
    def __enter__(self):return self
    def __exit__(self,*a):self.closed=True
    def settimeout(self,n):assert 0<n<=3
    def connect(self,address):assert address==('127.0.0.1',self.port)
    def sendall(self,data):self.sent.append(data)
    def recv(self,n):
        if not self.raw:raise socket.timeout()
        chunk=bytes(self.raw[:min(n,3)]);del self.raw[:len(chunk)];return chunk


class Drivers(unittest.TestCase):
    def budget(self):return 2.5
    def tuya(self,version='3.3',model='printer_3d'):
        return tuya.Tuya(dict(ip='127.0.0.1',model=model,protocol=version),
                         dict(device_id='synthetic',local_key=KEY.decode(),protocol=version))
    def reply33(self,data):
        raw=b'\0'*4+b'3.3'+b'\0'*12+cipher_ecb(json.dumps(data).encode())
        head=struct.pack('>IIII',0x55aa,1,10,len(raw)+8)
        return head+raw+struct.pack('>II',binascii.crc32(head+raw)&0xffffffff,0xaa55)
    def reply35(self,cmd,raw,key):
        raw=b'\0'*4+raw;nonce=b'R'*12
        head=struct.pack('>IHIII',0x6699,0,100,cmd,len(raw)+28)
        return head+nonce+AESGCM(key).encrypt(nonce,raw,head[4:])+struct.pack('>I',0x9966)

    def test_tuya33_short_single_query_scales_and_optional_energy(self):
        d=self.tuya();wire=Wire([self.reply33({'devId':'synthetic','dps':{'1':False,'18':250,'19':123,'20':2315,'17':1234}})],6668)
        with patch('tuya_driver.socket.socket',return_value=wire):
            self.assertFalse(d.read('power',self.budget));self.assertEqual(d.read('power_w',self.budget),12.3)
            self.assertEqual(d.read('voltage_v',self.budget),231.5);self.assertEqual(d.read('current_a',self.budget),.25)
        self.assertTrue(wire.closed);self.assertEqual(len(wire.sent),1)
        prefix,seq,cmd,n=struct.unpack('>IIII',wire.sent[0][:16]);self.assertEqual(cmd,10)
        self.assertEqual(json.loads(cipher_ecb(wire.sent[0][16:-8],decrypt=True))['devId'],'synthetic')
        self.assertNotIn('energy_kwh',d.capabilities)
        d.energy_scale=.001;d.capabilities=dict(d.capabilities,energy_kwh=Capability('sensor','number',unit='kWh'))
        self.assertEqual(d.read('energy_kwh',self.budget),1.234)

    def test_tuya35_authenticated_negotiation_query_only(self):
        local=b'L'*16;remote=b'Z'*16
        session=AESGCM(KEY).encrypt(local[:12],bytes(a^b for a,b in zip(local,remote)),None)[:16]
        replies=[self.reply35(4,remote+hmac.digest(KEY,local,'sha256'),KEY),
                 self.reply35(16,b'',session),self.reply35(16,b'{"dps":{"1":true}}',session)]
        wire=Wire(replies,6668);d=self.tuya('3.5','co2_reactor')
        with patch('tuya_driver.os.urandom',side_effect=lambda n:local if n==16 else b'N'*n),patch('tuya_driver.socket.socket',return_value=wire):
            self.assertTrue(d.read('power',self.budget))
        commands=[]
        for packet in wire.sent:
            _,zero,seq,cmd,n=struct.unpack('>IHIII',packet[:18]);commands.append(cmd)
            key=KEY if cmd in (3,5) else session
            raw=AESGCM(key).decrypt(packet[18:30],packet[30:-4],packet[4:18])
            if cmd==16:self.assertEqual(raw,b'{}')
            if cmd==5:self.assertEqual(raw,hmac.digest(KEY,remote,'sha256'))
        self.assertEqual(commands,[3,5,16]);self.assertTrue(wire.closed)

    def test_tuya35_printer_requests_fresh_metering_before_query(self):
        local=b'L'*16;remote=b'Z'*16
        session=AESGCM(KEY).encrypt(local[:12],bytes(a^b for a,b in zip(local,remote)),None)[:16]
        push=b'3.5'+b'\0'*6+b'^%\0\0\0\1'+b'{"protocol":4,"data":{"dps":{"18":145,"19":178,"20":2311}}}'
        stale=b'{"dps":{"1":true,"18":0,"19":0,"20":2315}}'
        for replies,watts in (([self.reply35(8,push,session),self.reply35(18,b'',session),self.reply35(16,stale,session)],17.8),):
            with self.subTest(watts=watts):
                replies=[self.reply35(4,remote+hmac.digest(KEY,local,'sha256'),KEY)]+replies
                wire=Wire(replies,6668);d=self.tuya('3.5')
                with patch('tuya_driver.os.urandom',side_effect=lambda n:local if n==16 else b'N'*n),patch('tuya_driver.socket.socket',return_value=wire):
                    self.assertAlmostEqual(d.read('power_w',self.budget),watts);self.assertTrue(d.read('power',self.budget))
                commands=[];bodies={}
                for packet in wire.sent:
                    _,zero,seq,cmd,n=struct.unpack('>IHIII',packet[:18]);commands.append(cmd)
                    key=KEY if cmd in (3,5) else session
                    bodies[cmd]=AESGCM(key).decrypt(packet[18:30],packet[30:-4],packet[4:18])
                self.assertEqual(commands,[3,5,18,16]);self.assertEqual(json.loads(bodies[18]),{'dpId':[18,19,20]})

    def test_bad_checksum_wrong_identity_missing_dp_timeout_and_gcm(self):
        for packet in [self.reply33({'devId':'other','dps':{'1':True}}),self.reply33({'dps':{}}),
                       self.reply33({'dps':{'1':'on'}}),self.reply33({'dps':{'1':True}})[:-1]+b'X',b'']:
            with self.subTest(packet=packet[:4]):
                wire=Wire([packet],6668)
                with patch('tuya_driver.socket.socket',return_value=wire),self.assertRaises(Exception):self.tuya().read('power',self.budget)
                self.assertTrue(wire.closed);self.assertEqual(len(wire.sent),1)
        packet=self.reply35(4,b'R'*16+b'wrong'*6+b'!!',KEY)
        for raw in (packet,packet[:-5]+bytes([packet[-5]^1])+packet[-4:]):
            wire=Wire([raw],6668)
            with patch('tuya_driver.socket.socket',return_value=wire),self.assertRaises(Exception):self.tuya('3.5').read('power',self.budget)
            self.assertEqual(len(wire.sent),1)

    def test_known_aes_vectors_and_magic_real_reply(self):
        # NIST SP800-38A ECB first block (PKCS#7 adds one extra block).
        key=bytes.fromhex('2b7e151628aed2a6abf7158809cf4f3c');raw=bytes.fromhex('6bc1bee22e409f96e93d7e117393172a')
        self.assertEqual(tuya.ecb(key,raw)[:16].hex(),'3ad77bb40d7a3660a89ecaf32466ef97')
        reply=bytes.fromhex('810623611301a895830004005a3d')
        wire=Wire([reply],5577)
        timers=bytes.fromhex('b0b1b2b30001010100' '02e006')
        timer_wire=Wire([timers+bytes([sum(timers)&255])],5577)
        d=magic.MagicHome(dict(ip='127.0.0.1',model='AK001-ZJ21413'),{})
        with patch('magic_home_driver.socket.socket',side_effect=[wire,timer_wire]):
            self.assertEqual(d.read('power',self.budget),dict(on=True,rgb=[168,149,131],white=0))
        self.assertEqual(wire.sent,[bytes.fromhex('818a8b96')]);self.assertTrue(wire.closed)
        self.assertEqual(timer_wire.sent,[bytes.fromhex('b0b1b2b3000101010002e006b1')]);self.assertEqual(d.metadata,{'power':{'timers':[]}})
        for raw in (reply[:-1],reply[:-1]+b'X',reply[:3]+b'\x25'+reply[4:]):
            with self.assertRaises(ValueError):magic.decode(raw)
        for driver in (d,self.tuya(),ew.EWeLink(dict(ip='127.0.0.1',model='CK-BL602-4SW-HS',deviceid='synthetic0'),dict(deviceid='synthetic0',devicekey='synthetic'))):
            with patch('socket.socket',side_effect=AssertionError('No write socket')),self.assertRaises(ValueError):driver.write('timer',True,self.budget,'x')

    def envelope(self,data,deviceid='synthetic0'):
        iv=bytes(range(16));key=hashlib.md5(b'synthetic').digest()
        p=padding.PKCS7(128).padder();raw=p.update(json.dumps(data).encode())+p.finalize()
        c=Cipher(algorithms.AES(key),modes.CBC(iv)).encryptor()
        return dict(deviceid=deviceid,encrypt=True,iv=base64.b64encode(iv).decode(),data=base64.b64encode(c.update(raw)+c.finalize()).decode())

    def test_ewelink_encrypted_info_four_channels_and_metadata(self):
        data=dict(switches=[dict(outlet=i,switch='on' if i%2 else 'off') for i in range(4)],
            pulses=[dict(outlet=i,pulse='on',width=n) for i,n in enumerate([4000,1800000,3500,2500])],configure=[dict(outlet=0,startup='off')])
        outer=self;calls=[]
        class Response:
            status=200
            def read(self,n):return json.dumps(outer.envelope(data)).encode()
        class HTTP:
            def __init__(self,ip,port,timeout):assert (ip,port)==('127.0.0.1',8081)
            def request(self,method,path,body,headers):
                calls.append((method,path));value=json.loads(body)
                outer.assertEqual(ew.decrypt(value,'synthetic','synthetic0'),{})
            def getresponse(self):return Response()
            def close(self):pass
        d=ew.EWeLink(dict(ip='127.0.0.1',model='CK-BL602-4SW-HS',deviceid='synthetic0'),dict(deviceid='synthetic0',devicekey='synthetic'))
        with patch('ewelink_driver.http.client.HTTPConnection',HTTP):
            self.assertEqual([d.read(f'channel_{i}',self.budget) for i in range(1,5)],[False,True,False,True])
        self.assertEqual(calls,[('POST','/zeroconf/info')]);self.assertEqual(d.metadata['channel_2']['pulse_width_ms'],1800000)
        self.assertEqual(d.metadata['channel_1']['startup'],'off')
        for wrong in ('other',None):
            msg=self.envelope(data,wrong)
            with self.assertRaises(ValueError):ew.decrypt(msg,'synthetic','synthetic0')
        for value in ('bad','A'*100):
            msg=self.envelope(data);msg['data']=value
            with self.assertRaises(Exception):ew.decrypt(msg,'synthetic','synthetic0')
        iv=bytes(16);payload=ew.encrypt({},'synthetic',iv)
        self.assertEqual(ew.decrypt(dict(deviceid='synthetic0',encrypt=True,iv=base64.b64encode(iv).decode(),data=payload),'synthetic','synthetic0'),{})

    def test_mdns_txt_fallback_parser_identity_and_compression_bounds(self):
        msg=self.envelope({'switches':[]});msg['id']=msg.pop('deviceid');msg['encrypt']='true';msg['data1']=msg.pop('data')
        name=b'\x04test\x08_ewelink\x04_tcp\x05local\0'
        txt=b''.join(bytes([len(v)])+v for k,x in msg.items() for v in [(k+'='+x).encode()])
        packet=struct.pack('!6H',0,0x8400,0,1,0,0)+name+struct.pack('!HHIH',16,1,30,len(txt))+txt
        records=ew.txt_records(packet);self.assertEqual(records[0]['id'],'synthetic0')
        d=ew.EWeLink(dict(ip='127.0.0.1',model='CK-BL602-4SW-HS',deviceid='synthetic0'),dict(deviceid='synthetic0',devicekey='synthetic'))
        class UDP:
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def settimeout(self,n):pass
            def sendto(self,p,address):assert address==('224.0.0.251',5353) and b'_ewelink' in p
            def recvfrom(self,n):return packet,('127.0.0.1',5353)
        with patch('ewelink_driver.socket.socket',return_value=UDP()):self.assertEqual(d.mdns(self.budget),{'switches':[]})
        for raw in (packet[:-2],struct.pack('!6H',0,0x8400,0,1,0,0)+b'\xc0\x0c'):
            with self.assertRaises(ValueError):ew.txt_records(raw)
        # Only explicit unsupported info response invokes fallback, not bad identity.
        class HTTP:
            def __init__(self,*a,**k):pass
            def request(self,*a,**k):pass
            def getresponse(self):return types.SimpleNamespace(status=404)
            def close(self):pass
        with patch('ewelink_driver.http.client.HTTPConnection',HTTP),patch.object(d,'mdns',return_value={'ok':True}) as fallback:
            self.assertEqual(d.query(self.budget),{'ok':True});fallback.assert_called_once()

    def test_registry_config_validation_and_round_failure_clears_all(self):
        devices=json.loads((ROOT/'roles/desk_smart_devices/config.example.json').read_text())['devices']
        for declaration in devices[2:]:
            secrets={'ewelink':dict(deviceid='10025890d7',devicekey='synthetic'),
                     'tuya':dict(device_id='synthetic',local_key=KEY.decode(),protocol=declaration.get('protocol')),'magic_home':{}}
            driver=make_driver(declaration,secrets[declaration['driver']]);self.assertEqual(set(driver.capabilities),set(declaration['capabilities']))
        c=config();c['devices']=devices;validate(c)
        owner=types.SimpleNamespace(generation='a'*32,until=time.clock_gettime(time.CLOCK_BOOTTIME)+20,owned=lambda:True)
        class Driver:
            capabilities={'one':Capability('switch','boolean'),'two':Capability('sensor','number')}
            def read(self,cap,budget):
                budget()
                if cap=='two':raise TimeoutError()
                return True
        owner.worker=Worker('test',Driver(),owner)
        poll_once(owner);status=owner.worker.status()
        self.assertEqual(status['availability'],{'one':True,'two':False})
        # A later failed round keeps the last confirmed value until it ages out.
        Driver.read=lambda self,cap,budget:(_ for _ in ()).throw(TimeoutError())
        poll_once(owner);self.assertEqual(owner.worker.status()['observed'],{'one':True})
        with patch('socket.socket',side_effect=AssertionError('Expired lease IO')):
            owner.until=0;poll_once(owner)

    def test_passive_standby_never_invokes_any_driver(self):
        async def run():
            stop=asyncio.Event();owner=types.SimpleNamespace(owned=lambda:False)
            with patch('service.poll_once',side_effect=AssertionError('Standby device IO')):
                task=asyncio.create_task(poll(owner,stop));await asyncio.sleep(.01);stop.set();await task
        asyncio.run(run())

    def test_real_multicap_poll_one_tuya_connection_and_new_round_refresh(self):
        packets=[self.reply33({'dps':{'1':True,'18':100,'19':40,'20':2315}}),self.reply33({'dps':{'1':False,'18':200,'19':50,'20':2300}})]
        wires=[Wire([p],6668) for p in packets]
        driver=self.tuya()
        owner=types.SimpleNamespace(generation='a'*32,until=time.clock_gettime(time.CLOCK_BOOTTIME)+20,owned=lambda:True)
        owner.worker=Worker('printer_3d',driver,owner)
        with patch('tuya_driver.socket.socket',side_effect=wires) as factory:
            poll_once(owner);state=owner.worker.status()
            self.assertEqual(state['observed'],dict(power=True,power_w=4.,voltage_v=231.5,current_a=.1))
            poll_once(owner);self.assertFalse(owner.worker.status()['observed']['power'])
            self.assertEqual(factory.call_count,2)
        self.assertTrue(all(w.closed and len(w.sent)==1 for w in wires))

    def test_loss_of_ownership_mid_round_prevents_next_capability(self):
        owner=types.SimpleNamespace(generation='a'*32,until=time.clock_gettime(time.CLOCK_BOOTTIME)+20,owned=lambda:True)
        calls=[]
        class Driver:
            capabilities={f'channel_{i}':Capability('switch','boolean') for i in range(1,5)}
            def read(self,cap,budget):
                calls.append(cap);budget();owner.owned=lambda:False
                return True
        owner.worker=Worker('dosing',Driver(),owner)
        with patch('socket.socket',side_effect=AssertionError('No unexpected socket')):poll_once(owner)
        self.assertEqual(calls,['channel_1']);self.assertFalse(owner.worker.status()['available'])
