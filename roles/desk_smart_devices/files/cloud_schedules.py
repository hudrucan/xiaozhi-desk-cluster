"""Read-only cloud schedule clients. No command/timer mutation API exists here."""
import asyncio
import base64
import copy
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlencode, urlsplit
from config_journal import atomic, encoded

INTERVAL = 600
EW = {r:f'{r}-apia.coolkit.cc' for r in ('as','eu','us','cn')}
MI = {r:('' if r=='cn' else r+'.')+'api.io.mi.com' for r in ('cn','de','us','ru','tw','sg','in','i2')}
MI_UA = 'Android-7.1.1-1.0.0-ONEPLUS A3010-136-ABCDEF APP/xiaomi.smarthome APPV/62830'  # serviceLogin answers 70016 without a User-Agent.
MI_STS = 'sts.api.io.mi.com'  # Xiaomi serviceLogin redirects here, not to the regional API host.
HOSTS = set(EW.values()) | set(MI.values()) | {MI_STS, 'account.xiaomi.com'}


class AuthExpired(Exception): pass
class Unsupported(Exception): pass


class HTTPS:
    def __call__(self,method,host,path,headers=None,body=None,budget=lambda:3):
        if host not in HOSTS or method not in ('GET','POST') or not path.startswith('/'):
            raise ValueError('Cloud destination denied')
        route=urlsplit(path).path
        allowed=(host in EW.values() and (method,route) in (('GET','/v2/device/thing/status'),('POST','/v2/user/refresh'))
            or host in MI.values() and ((method,route)==('POST','/app/scene/list') or method=='GET' and route.startswith('/sts'))
            or host==MI_STS and method=='GET' and route.startswith('/sts')
            or host=='account.xiaomi.com' and (method,route)==('GET','/pass/serviceLogin'))
        if not allowed:raise ValueError('Cloud operation denied')
        conn=http.client.HTTPSConnection(host,timeout=min(3,budget()))
        try:
            budget();conn.request(method,path,body=body,headers=headers or {})
            conn.sock.settimeout(min(3,budget()))
            response=conn.getresponse()
            raw=bytearray()
            while True:
                conn.sock.settimeout(min(3,budget()))
                chunk=response.read1(min(16384,1048577-len(raw)))
                if not chunk:break
                raw.extend(chunk)
                if len(raw)>1048576:raise ValueError('Cloud reply too large')
            budget()
            if response.status in (401,403):raise AuthExpired()
            if response.status!=200:raise OSError('Cloud HTTP failure')
            return bytes(raw),response.getheaders()
        finally:conn.close()


def obj(raw):
    value=json.loads(raw)
    if not isinstance(value,dict):raise ValueError('Cloud object required')
    return value


def ew_timers(params):
    if not isinstance(params,dict) or not isinstance(params.get('timers'),list):raise Unsupported()
    rows=[]
    for timer in params['timers'][:64]:
        if not isinstance(timer,dict):continue
        at=timer.get('at'); kind=timer.get('type')
        if kind not in ('repeat','once','duration') or not isinstance(at,str):continue
        action=timer.get('do',{})
        actions=action.get('switches') if isinstance(action,dict) else None
        actions=actions if isinstance(actions,list) else [action]
        for act in actions[:4]:
            if not isinstance(act,dict):continue
            row=dict(type=kind,at=at,repeat='cron' if kind=='repeat' else 'none',enabled=timer.get('enabled') in (True,1,'1'),timezone='UTC')
            if act.get('switch') in ('on','off'):row['action']=act['switch']
            outlet=act.get('outlet')
            if type(outlet) is int and 0<=outlet<4:row['channel']=f'channel_{outlet+1}'
            rows.append(row)
    return rows


def mi_timers(result):
    if isinstance(result,dict):result=list(result.values())
    if not isinstance(result,list):raise Unsupported()
    rows=[]
    for scene in result[:64]:
        if not isinstance(scene,dict) or not isinstance(scene.get('setting'),dict):raise Unsupported()
        setting=scene['setting']
        for action in ('on','off'):
            at=setting.get(action+'_time')
            if not isinstance(at,str):continue
            # Holiday filters need a country calendar, not a guessed weekday.
            row=dict(type='repeat',at=at,repeat='cron',action=action,
                enabled=setting.get('enable_timer') in (True,1,'1') and setting.get('enable_timer_'+action) in (True,1,'1'))
            if setting.get(action+'_filter'):row['repeat']='unsupported_calendar'
            if str(setting.get('timer_type','0'))=='1':
                row.update(type='countdown',repeat='unsupported_countdown')
            if str(setting.get('timer_type','0'))=='1':
                row.update(type='countdown',repeat='unsupported_countdown')
            rows.append(row)
    return rows


def rc4(key,data):
    # RC4-drop1024 is required by the legacy Xiaomi app API (not TLS replacement).
    s=list(range(256));j=0
    for i in range(256):
        j=(j+s[i]+key[i%len(key)])%256;s[i],s[j]=s[j],s[i]
    i=j=0;out=bytearray()
    for n,value in enumerate(bytes(1024)+data):
        i=(i+1)%256;j=(j+s[i])%256;s[i],s[j]=s[j],s[i]
        byte=value^s[(s[i]+s[j])%256]
        if n>=1024:out.append(byte)
    return bytes(out)


class Client:
    def __init__(self,provider,session,request=None,save=lambda session:None):
        self.provider=provider;self.session=copy.deepcopy(session);self.request=request or HTTPS();self.save=save
        self.lock=threading.Lock()

    def call(self,method,host,path,headers,body,budget):
        raw,_=self.request(method,host,path,headers,body,budget)
        return obj(raw)

    def fetch(self,device,budget):
        # Serializes refresh within one account without taking the device IO lane.
        with self.lock:
            budget()
            fetch={'ewelink':self.ewelink,'xiaomi':self.xiaomi}.get(self.provider)
            if fetch is None:raise Unsupported()
            was_fresh=self.session.get('expires_at',0)>time.time()+60
            try:return fetch(device,budget)
            except AuthExpired:
                if not was_fresh:raise
                # A server can revoke the access token before the locally estimated expiry.
                # Refresh once, then repeat only the read. Never replay a device command.
                self.session['expires_at']=0
                budget()
                return fetch(device,budget)

    def ewelink(self,device,budget):
        s=self.session;host=EW[s['region']]
        headers={'Authorization':'Bearer '+s['at'],'X-CK-Appid':s['appid'],'Content-Type':'application/json'}
        if s.get('expires_at',0)<=time.time()+60:
            value=self.call('POST',host,'/v2/user/refresh',headers,json.dumps({'rt':s['rt']}).encode(),budget)
            if value.get('error')!=0:raise AuthExpired()
            data=value['data'];s.update(at=data['at'],rt=data['rt'],expires_at=time.time()+29*86400)
            self.save(s);headers['Authorization']='Bearer '+s['at']
        path='/v2/device/thing/status?'+urlencode({'type':1,'id':device['deviceid'],'params':'timers'})
        value=self.call('GET',host,path,headers,None,budget)
        if value.get('error') in (401,402,10001):raise AuthExpired()
        if value.get('error')!=0:raise Unsupported()
        return ew_timers(value.get('data',{}).get('params'))

    def xiaomi(self,device,budget):
        return mi_timers(self.xiaomi_api('/app/scene/list',{'st_id':8,'did':str(device['did']),'identify':''},budget))

    def xiaomi_api(self,path,payload,budget):
        s=self.session
        if s.get('expires_at',0)<=time.time()+60:
            cookies='userId='+s['user_id']+'; passToken='+s['pass_token']
            raw,_=self.request('GET','account.xiaomi.com','/pass/serviceLogin?sid=xiaomiio&_json=true',
                {'Cookie':cookies,'User-Agent':MI_UA},None,budget)
            result=obj(raw.replace(b'&&&START&&&',b''))
            if not result.get('ssecurity') or not result.get('location'):raise AuthExpired()
            url=urlsplit(result['location'])
            if url.scheme!='https' or url.hostname not in {*MI.values(),MI_STS} or url.port not in (None,443):raise AuthExpired()
            _,headers=self.request('GET',url.hostname,url.path+('?' +url.query if url.query else ''),{'User-Agent':MI_UA},None,budget)
            from http.cookies import SimpleCookie
            jar=SimpleCookie()
            for name,value in headers:
                if name.lower()=='set-cookie':jar.load(value)
            if 'serviceToken' not in jar:raise AuthExpired()
            s.update(ssecurity=result['ssecurity'],service_token=jar['serviceToken'].value,
                pass_token=result.get('passToken',s['pass_token']),expires_at=time.time()+86400)
            self.save(s)
        nonce=base64.b64encode(os.urandom(8)+int(time.time()/60).to_bytes(4,'big')).decode()
        key=hashlib.sha256(base64.b64decode(s['ssecurity'])+base64.b64decode(nonce)).digest();signed=base64.b64encode(key).decode()
        fields={'data':json.dumps(payload,separators=(',',':'))}
        def signature(params):
            parts=['POST',path.removeprefix('/app')]+[f'{k}={v}' for k,v in params.items()]+[signed]
            return base64.b64encode(hashlib.sha1('&'.join(parts).encode()).digest()).decode()
        fields['rc4_hash__']=signature(fields)
        fields={k:base64.b64encode(rc4(key,v.encode())).decode() for k,v in fields.items()}
        fields.update(signature=signature(fields),ssecurity=s['ssecurity'],_nonce=nonce)
        headers={'User-Agent':MI_UA,'Cookie':'userId='+s['user_id']+'; serviceToken='+s['service_token']+'; yetAnotherServiceToken='+s['service_token'],
            'Content-Type':'application/x-www-form-urlencoded','MIOT-ENCRYPT-ALGORITHM':'ENCRYPT-RC4',
            'x-xiaomi-protocal-flag-cli':'PROTOCAL-HTTP2'}
        raw,_=self.request('POST',MI[s['region']],path,headers,urlencode(fields).encode(),budget)
        try:value=obj(rc4(key,base64.b64decode(raw,validate=True)))
        except (ValueError,TypeError):
            plain=obj(raw)
            if plain.get('code') in (3,-3,-6):raise AuthExpired()
            raise Unsupported()
        if value.get('code') in (3,-3,-6):raise AuthExpired()
        if value.get('code')!=0:raise Unsupported()
        return value.get('result')


class CloudSchedules:
    def __init__(self,controllers,credentials,root,request=None,monotonic=time.monotonic):
        self.controllers=controllers;self.clock=monotonic;self.cache={};self.due={};self.lock=threading.Lock()
        credentials=credentials if isinstance(credentials,dict) else {}
        self.clients={};self.devices=credentials.get('devices',{})
        if not isinstance(self.devices,dict):self.devices={}
        accounts=credentials.get('accounts',{})
        if not isinstance(accounts,dict):accounts={}
        for provider,initial in accounts.items():
            if provider not in ('xiaomi','ewelink') or not isinstance(initial,dict):continue
            path=Path(root)/('cloud-'+provider+'.json')
            session=initial
            if path.exists():
                from service import private_json
                try:
                    saved=private_json(path)
                    if saved.get('seed')==hashlib.sha256(encoded(initial)).hexdigest():session=saved['session']
                except Exception:pass  # A broken optional cache never stops local power polling.
            def save(value,path=path,initial=initial):
                atomic(path,encoded(dict(seed=hashlib.sha256(encoded(initial)).hexdigest(),session=value)))
            self.clients[provider]=Client(provider,session,request,save)

    def metadata(self,ident,generation):
        with self.lock:item=self.cache.get(ident)
        if not item or item[0]!=generation:return {}
        value=copy.deepcopy(item[1])
        if self.clock()-item[2]>INTERVAL+30:return {'schedule_status':'cloud_stale'}
        return value

    async def once(self):
        from toggle_contract import schedules
        for ident,declaration in self.devices.items():
            controller=self.controllers.get(ident)
            if not controller or not controller.owned() or not controller.eligible():continue
            generation=controller.generation;key=(ident,generation)
            if self.clock()<self.due.get(key,0):continue
            self.due={k:v for k,v in self.due.items() if k[0]!=ident}
            self.due[key]=self.clock()+INTERVAL
            deadline=self.clock()+4
            def budget():
                if (not controller.owned() or controller.generation!=generation
                        or not controller.eligible() or self.clock()>=deadline
                        or controller.until-controller.clock()<=1):raise TimeoutError('Cloud ownership/deadline lost')
                return min(deadline-self.clock(),controller.until-controller.clock()-1)
            try:
                if not isinstance(declaration,dict):raise Unsupported()
                rows=await asyncio.to_thread(self.clients[declaration['provider']].fetch,declaration,budget)
                budget()
                for row in rows:row.setdefault('timezone',declaration.get('timezone','Asia/Ho_Chi_Minh'))
                value=schedules(dict(timers=rows,schedule_status='cloud',schedule_updated_at=time.time()))
            except AuthExpired:value={'schedule_status':'cloud_auth_expired'}
            except Unsupported:value={'schedule_status':'cloud_not_supported'}
            except Exception:value={'schedule_status':'cloud_error'}
            if controller.owned() and controller.generation==generation and controller.eligible():
                with self.lock:self.cache[ident]=(generation,value,self.clock())

    async def run(self,stop):
        while not stop.is_set():
            await self.once()
            try:await asyncio.wait_for(stop.wait(),1)
            except TimeoutError:pass
