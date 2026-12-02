"""Encrypted eWeLink info and one-outlet power control, with bounded owner-side mDNS fallback.
Wire format reference: AlexxIT/SonoffLAN (MIT). CBC provides no authenticity.
"""
import base64
import hashlib
import http.client
import json
import os
import socket
import struct
import time
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from driver import Capability


def encrypt(data,key,iv):
    pad = padding.PKCS7(128).padder()
    raw = pad.update(json.dumps(data,separators=(',',':')).encode())+pad.finalize()
    ctx = Cipher(algorithms.AES(hashlib.md5(key.encode()).digest()),modes.CBC(iv)).encryptor()
    return base64.b64encode(ctx.update(raw)+ctx.finalize()).decode()


def decrypt(message,key,deviceid,require_id=False):
    if (not isinstance(message,dict) or (require_id and message.get('id')!=deviceid)
            or any(message[k]!=deviceid for k in ('id','deviceid') if k in message)
            or message.get('encrypt') not in (True,'true') or message.get('error',0)!=0):
        raise ValueError('Invalid eWeLink identity/envelope')
    iv = base64.b64decode(message['iv'],validate=True)
    raw = base64.b64decode(message['data'],validate=True)
    if len(iv)!=16 or not raw or len(raw)>16384 or len(raw)%16: raise ValueError('Invalid encrypted data')
    ctx = Cipher(algorithms.AES(hashlib.md5(key.encode()).digest()),modes.CBC(iv)).decryptor()
    plain = ctx.update(raw)+ctx.finalize(); pad = padding.PKCS7(128).unpadder()
    data = json.loads(pad.update(plain)+pad.finalize())
    if not isinstance(data,dict): raise ValueError('Invalid info')
    return data


def txt_records(packet):
    """Bounded DNS name decoder, including compression, never recurse on pointers."""
    if len(packet)<12 or len(packet)>16384: raise ValueError('Invalid DNS packet')
    _,flags,questions,answers,authority,additional = struct.unpack('!6H',packet[:12])
    if not flags&0x8000 or flags&15 or questions+answers+authority+additional>128:
        raise ValueError('Invalid DNS response')
    def name(pos):
        labels=[]; end=None; seen=set()
        for _ in range(128):
            if pos>=len(packet) or pos in seen: raise ValueError('Invalid DNS name')
            seen.add(pos); n=packet[pos];pos+=1
            if n&0xc0==0xc0:
                if pos>=len(packet): raise ValueError('Invalid pointer')
                if end is None: end=pos+1
                pos=((n&63)<<8)|packet[pos];continue
            if n&0xc0 or n>63 or pos+n>len(packet): raise ValueError('Invalid label')
            if not n: return '.'.join(labels).lower(),end if end is not None else pos
            labels.append(packet[pos:pos+n].decode('ascii'));pos+=n
        raise ValueError('Long DNS name')
    pos=12
    for _ in range(questions):
        _,pos=name(pos);pos+=4
        if pos>len(packet): raise ValueError('Truncated question')
    records=[]
    for _ in range(answers+authority+additional):
        label,pos=name(pos)
        if pos+10>len(packet): raise ValueError('Truncated DNS RR')
        kind,cls,ttl,n=struct.unpack('!HHIH',packet[pos:pos+10]);pos+=10
        end=pos+n
        if end>len(packet): raise ValueError('Truncated DNS data')
        if kind==16 and cls&0x7fff==1 and label.endswith('._ewelink._tcp.local'):
            values={}
            while pos<end:
                size=packet[pos];pos+=1
                if pos+size>end: raise ValueError('Truncated TXT')
                text=packet[pos:pos+size].decode('utf-8');pos+=size
                k,sep,v=text.partition('=')
                if k in values or not sep: raise ValueError('Invalid TXT')
                values[k]=v
            records.append(values)
        pos=end
    return records


class EWeLink:
    capabilities={f'channel_{i}':Capability('switch','boolean',writable=True) for i in range(1,5)}

    def __init__(self,declaration,secret):
        self.ip=declaration['ip'];self.id=secret['deviceid'];self.key=secret['devicekey']
        if (declaration['model']!='CK-BL602-4SW-HS' or self.id!=declaration['deviceid']
                or not isinstance(self.key,str) or not self.key): raise ValueError('Invalid eWeLink configuration')
        self.cache=None;self.at=0.;self.metadata={}

    def mdns(self,budget):
        labels=b''.join(bytes([len(s)])+s for s in (b'_ewelink',b'_tcp',b'local'))+b'\0'
        # Unicast-response bit; no passive standby listener or permanent socket.
        query=struct.pack('!6H',0,0,1,0,0,0)+labels+struct.pack('!HH',12,0x8001)
        # The relay often misses one mDNS query; wait up to 2 s and re-ask every
        # 0.5 s instead of failing the whole round on the first silent window.
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as sock:
            end=time.monotonic()+min(2.,budget());resend=0.
            for _ in range(64):
                now=time.monotonic()
                if now>=end: break
                if now>=resend:
                    sock.sendto(query,('224.0.0.251',5353));resend=now+.5
                sock.settimeout(max(.01,min(resend,end)-now))
                try: packet,peer=sock.recvfrom(16385)
                except socket.timeout: continue
                budget()
                if peer[0]!=self.ip: continue
                for message in txt_records(packet):
                    if message.get('id')!=self.id: continue
                    message['data']=''.join(message.get('data'+str(i),'') for i in range(1,5))
                    return decrypt(message,self.key,self.id,require_id=True)
        raise ValueError('No matching eWeLink TXT')

    def query(self,budget):
        iv=os.urandom(16)
        body=json.dumps(dict(sequence=str(int(time.time()*1000)),deviceid=self.id,selfApikey='123',
            data=encrypt({},self.key,iv),encrypt=True,iv=base64.b64encode(iv).decode()),separators=(',',':'))
        conn=http.client.HTTPConnection(self.ip,8081,timeout=min(.65,budget()))
        unsupported=False
        try:
            budget();conn.request('POST','/zeroconf/info',body=body,headers={'Content-Type':'application/json'})
            budget();response=conn.getresponse()
            if response.status in (404,405,501): unsupported=True
            elif response.status!=200: raise ValueError('Info request failed')
            else:
                raw=response.read(16385);budget()
                if len(raw)>16384: raise ValueError('Info response too large')
                message=json.loads(raw)
                # An explicit firmware unsupported-command error permits TXT fallback;
                # identity/integrity failures do not trigger another transport.
                if isinstance(message,dict) and message.get('error')==400: unsupported=True
                else: return decrypt(message,self.key,self.id)
        finally:
            conn.close()
        if unsupported: return self.mdns(budget)
        raise ValueError('No info response')

    def begin_poll(self):
        self.cache = None

    def read(self,capability,budget):
        if capability not in self.capabilities: raise ValueError('Unsupported capability')
        budget()
        if self.cache is None:
            self.cache=None
            data=self.query(budget)
            switches=data.get('switches')
            if (not isinstance(switches,list) or len(switches)!=4
                    or {x.get('outlet') for x in switches if isinstance(x,dict)}!={0,1,2,3}
                    or any(x.get('switch') not in ('on','off') for x in switches)):
                raise ValueError('Invalid channel state')
            self.cache={f"channel_{x['outlet']+1}":x['switch']=='on' for x in switches}
            # Read observed firmware values only; never configure pulse/startup.
            self.metadata={f'channel_{i}':{} for i in range(1,5)}
            for field in ('pulses','configure'):
                rows=data.get(field,[])
                if not isinstance(rows,list): continue
                for row in rows[:4]:
                    if not isinstance(row,dict) or type(row.get('outlet')) is not int or row['outlet'] not in range(4): continue
                    target=self.metadata[f"channel_{row['outlet']+1}"]
                    for key in ('pulse','startup'):
                        if row.get(key) in ('on','off','stay'): target[key]=row[key]
                    width=row.get('width',row.get('pulseWidth'))
                    if type(width) is int and 0<=width<=86400000: target['pulse_width_ms']=width
            for target in self.metadata.values():
                target['timers']=data.get('timers')
            self.at=time.monotonic()
        budget()
        return self.cache[capability]

    def write(self,capability,value,budget,operation_id):
        from toggle_contract import power
        power(capability,value)
        if capability not in self.capabilities:raise ValueError('Unsupported channel')
        # A single outlet only. Never echo info/pulses/configure back to firmware.
        iv=os.urandom(16)
        data={'switches':[{'outlet':int(capability[-1])-1,'switch':'on' if value else 'off'}]}
        body=json.dumps(dict(sequence=str(int(time.time()*1000)),deviceid=self.id,selfApikey='123',
            data=encrypt(data,self.key,iv),encrypt=True,iv=base64.b64encode(iv).decode()),separators=(',',':'))
        self.cache=None
        budget()
        conn=http.client.HTTPConnection(self.ip,8081,timeout=min(.65,budget()))
        try:
            budget();conn.request('POST','/zeroconf/switches',body=body,headers={'Content-Type':'application/json'})
            budget();response=conn.getresponse();raw=response.read(16385);budget()
            if response.status!=200 or len(raw)>16384:raise ValueError('Switch ACK unavailable')
            message=json.loads(raw)
            if not isinstance(message,dict) or type(message.get('error')) is not int or message['error']!=0:
                raise ValueError('Switch rejected')
        finally:conn.close()
        # ACK is not confirmation: the worker must read info again, without retrying this POST.
