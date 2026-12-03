"""Tuya LAN 3.3/3.5 reads and DP1-only power control. Framing reference: TinyTuya (MIT).
No discovery, heartbeat, persistent connection or automatic command retries.
"""
import binascii
import hashlib
import hmac
import json
import os
import socket
import struct
import time
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives import padding
from driver import Capability


def ecb(key, data, decrypt=False):
    cipher = Cipher(algorithms.AES(key), modes.ECB())
    if decrypt:
        ctx = cipher.decryptor(); raw = ctx.update(data)+ctx.finalize()
        pad = padding.PKCS7(128).unpadder()
        return pad.update(raw)+pad.finalize()
    pad = padding.PKCS7(128).padder(); raw = pad.update(data)+pad.finalize()
    ctx = cipher.encryptor()
    return ctx.update(raw)+ctx.finalize()


def frame33(seq, cmd, raw):
    head = struct.pack('>IIII',0x55aa,seq,cmd,len(raw)+8)
    return head+raw+struct.pack('>II',binascii.crc32(head+raw)&0xffffffff,0xaa55)


def frame35(seq, cmd, raw, key, nonce=None):
    nonce = os.urandom(12) if nonce is None else nonce
    head = struct.pack('>IHIII',0x6699,0,seq,cmd,len(raw)+28)
    return head+nonce+AESGCM(key).encrypt(nonce,raw,head[4:])+struct.pack('>I',0x9966)


def receive(sock, budget, version, key):
    def exact(n):
        raw = b''
        while len(raw)<n:
            sock.settimeout(min(.8,budget()))
            chunk = sock.recv(n-len(raw))
            if not chunk: raise ValueError('Truncated frame')
            raw += chunk
        budget()
        return raw
    size = 16 if version=='3.3' else 18
    head = exact(size)
    if version=='3.3':
        prefix,seq,cmd,length = struct.unpack('>IIII',head)
        if prefix!=0x55aa or not 12<=length<=16384: raise ValueError('Invalid frame')
        tail = exact(length)
        crc,suffix = struct.unpack('>II',tail[-8:])
        if suffix!=0xaa55 or crc!=binascii.crc32(head+tail[:-8])&0xffffffff:
            raise ValueError('Invalid CRC')
        raw = tail[:-8]
    else:
        prefix,reserved,seq,cmd,length = struct.unpack('>IHIII',head)
        if prefix!=0x6699 or reserved!=0 or not 32<=length<=16384: raise ValueError('Invalid frame')
        tail = exact(length+4)
        if tail[-4:]!=struct.pack('>I',0x9966): raise ValueError('Invalid suffix')
        raw = AESGCM(key).decrypt(tail[:12],tail[12:-4],head[4:])
    if len(raw)<4 or raw[:4]!=b'\0'*4: raise ValueError('Device error')
    return seq,cmd,raw[4:]


class Tuya:
    def __init__(self, declaration, secret):
        self.ip = declaration['ip']; self.id = secret['device_id']
        self.version = str(secret['protocol']); self.key = secret['local_key'].encode()
        if (self.version not in ('3.3','3.5') or len(self.key)!=16 or not isinstance(self.id,str)
                or not self.id or declaration.get('protocol')!=self.version
                or declaration['model'] not in ('co2_reactor','printer_3d')):
            raise ValueError('Invalid Tuya definition')
        self.capabilities = {'power':Capability('switch','boolean',writable=True)}
        if declaration['model']=='printer_3d':
            self.capabilities.update({name:Capability('sensor','number',unit=unit) for name,unit in
                [('power_w','W'),('voltage_v','V'),('current_a','A')]})
            # DP17's reset/accumulation and scale have NOT been measured. Opt in only
            # after confirming both; never label an unverified counter kWh.
            if declaration.get('energy_kwh_per_count'):
                scale = declaration['energy_kwh_per_count']
                if type(scale) not in (int,float) or not 0<scale<=1: raise ValueError('Invalid energy scale')
                self.energy_scale = scale
                self.capabilities['energy_kwh'] = Capability('sensor','number',unit='kWh')
        self.refresh_dps=[18,19,20] if declaration['model']=='printer_3d' and self.version=='3.5' else []
        self.cache = None; self.at = 0.; self.metadata={}
        self.countdown_dp=declaration.get('countdown_dp')
        if self.countdown_dp is not None and (not isinstance(self.countdown_dp,str)
                or not self.countdown_dp.isdecimal() or not 1<int(self.countdown_dp)<256):
            raise ValueError('Invalid reviewed countdown DP')

    def query(self,budget,toggle=None):
        if toggle is not None:
            from toggle_contract import power
            power('power',toggle)
        budget(); pushed={}
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
            sock.settimeout(min(.8,budget())); sock.connect((self.ip,6668)); budget()
            def send(packet):
                sock.settimeout(min(.8,budget())); sock.sendall(packet); budget()
            key = self.key
            if self.version=='3.5':
                local = os.urandom(16)
                send(frame35(1,3,local,key))
                _,cmd,raw = receive(sock,budget,self.version,key)
                if cmd!=4 or len(raw)!=48 or not hmac.compare_digest(raw[16:],hmac.digest(key,local,'sha256')):
                    raise ValueError('Session negotiation rejected')
                remote = raw[:16]
                send(frame35(2,5,hmac.digest(key,remote,'sha256'),key))
                mixed = bytes(a^b for a,b in zip(local,remote))
                key = AESGCM(key).encrypt(local[:12],mixed,None)[:16]
                if toggle is None and self.refresh_dps:
                    # Metering DPs answer DP_QUERY from a stale cache until the plug is
                    # asked to re-measure (UPDATEDPS); it then pushes them as STATUS.
                    send(frame35(3,18,json.dumps({'dpId':self.refresh_dps}).encode(),key))
                    end=time.monotonic()+1.
                    while not pushed and time.monotonic()<end:
                        try:_,cmd,raw=receive(sock,lambda:min(budget(),max(.05,end-time.monotonic())),self.version,key)
                        except (socket.timeout,TimeoutError):break
                        if cmd==8 and raw:pushed=self.dps(raw)
                if toggle is None:send(frame35(4 if self.refresh_dps else 3,16,b'{}',key))
                else:
                    raw=json.dumps({'protocol':5,'t':int(time.time()),'data':{'dps':{'1':toggle}}},separators=(',',':')).encode()
                    send(frame35(3,13,b'3.5'+b'\0'*12+raw,key))
            else:
                raw = json.dumps(dict(gwId=self.id,devId=self.id,uid=self.id,t=str(int(time.time()))),separators=(',',':')).encode()
                if toggle is None:send(frame33(1,10,ecb(key,raw)))
                else:
                    raw=json.dumps(dict(devId=self.id,uid=self.id,t=str(int(time.time())),dps={'1':toggle}),separators=(',',':')).encode()
                    send(frame33(1,7,b'3.3'+b'\0'*12+ecb(key,raw)))
            # Some firmware first sends an empty ACK. Bound both frames and deadline.
            for _ in range(4):
                seq,cmd,raw = receive(sock,budget,self.version,key)
                if toggle is not None:
                    if (cmd not in (7,8,13) or (self.version=='3.3' and seq not in (0,1))):raise ValueError('Unexpected control ACK')
                    return None  # Framing/retcode checked; worker confirms with a separate read.
                if not raw or (self.version=='3.5' and cmd!=16): continue  # late ACK/push
                if cmd not in (8,10,16) or (self.version=='3.3' and seq not in (0,1)):
                    raise ValueError('Unexpected response')
                if self.version=='3.3':
                    if raw.startswith(b'3.3'+b'\0'*12): raw = raw[15:]
                    raw = ecb(key,raw,True)
                return {**self.dps(raw),**pushed}
            raise ValueError('No status')

    def dps(self,raw):
        # 3.5 STATUS pushes carry "3.5" plus 12 non-zero header bytes before JSON.
        if self.version=='3.5' and raw[:3]==b'3.5': raw=raw[15:]
        data = json.loads(raw)
        if not isinstance(data,dict) or any(data[k]!=self.id for k in ('devId','gwId') if k in data):
            raise ValueError('Device identity mismatch')
        nested=data.get('data')
        dps = data.get('dps',nested.get('dps') if isinstance(nested,dict) else None)
        if not isinstance(dps,dict): raise ValueError('Missing DPs')
        return dps

    def begin_poll(self):
        self.cache = None

    def read(self, capability, budget):
        budget()
        if capability not in self.capabilities: raise ValueError('Unsupported capability')
        try:
            if self.cache is None:
                self.cache = self.query(budget); self.at = time.monotonic()
                self.metadata={'power':{}}
                remaining=self.cache.get(self.countdown_dp) if self.countdown_dp else None
                if type(remaining) is int and 0<=remaining<=86400:self.metadata['power']['countdown_seconds']=remaining
            dp,scale = {'power':('1',1),'power_w':('19',.1),'voltage_v':('20',.1),
                        'current_a':('18',.001),'energy_kwh':('17',getattr(self,'energy_scale',1))}[capability]
            value = self.cache.get(dp)
            if capability=='power':
                if type(value) is not bool: raise ValueError('Invalid power')
                return value
            if type(value) not in (int,float) or not 0<=value<1e12: raise ValueError('Invalid measurement')
            return value*scale
        except Exception:
            self.cache = None
            raise

    def write(self,capability,value,budget,operation_id):
        from toggle_contract import power
        power(capability,value)
        if capability!='power':raise ValueError('Unsupported capability')
        self.cache=None
        self.query(budget,toggle=value)
