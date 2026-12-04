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
REFRESH_AHEAD = 3600
REFRESH_BUDGET = 12
FIRST_RETRY = 30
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
            sock=conn.sock
            sock.settimeout(min(3,budget()))
            response=conn.getresponse()
            raw=bytearray()
            while True:
                sock.settimeout(min(3,budget()))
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
        # Refresh replaces the session atomically. A read never waits for its I/O.
        with self.lock:
            session=self.session
        if session.get('expires_at',0)<=time.time():
            raise AuthExpired()
        try:
            if self.provider=='ewelink':
                return self.ewelink(device,session,budget)
            payload={'st_id':8,'did':str(device['did']),'identify':''}
            return mi_timers(self.xiaomi_api('/app/scene/list',payload,session,budget))
        except AuthExpired:
            with self.lock:
                if self.session is session:
                    self.session={**session,'expires_at':0}
            raise

    def refresh(self,budget):
        with self.lock:
            session=dict(self.session)
        if self.provider=='ewelink':
            self.refresh_ewelink(session,budget)
        else:
            self.refresh_xiaomi(session,budget)
        budget()
        self.save(session)
        with self.lock:
            self.session=session

    def refresh_ewelink(self,session,budget):
        host=EW[session['region']]
        headers={'Authorization':'Bearer '+session['at'],'X-CK-Appid':session['appid'],
                 'Content-Type':'application/json'}
        value=self.call('POST',host,'/v2/user/refresh',headers,json.dumps({'rt':session['rt']}).encode(),budget)
        if value.get('error')!=0:raise AuthExpired()
        data=value['data']
        session.update(at=data['at'],rt=data['rt'],expires_at=time.time()+29*86400)

    def ewelink(self,device,session,budget):
        headers={'Authorization':'Bearer '+session['at'],'X-CK-Appid':session['appid']}
        path='/v2/device/thing/status?'+urlencode({'type':1,'id':device['deviceid'],'params':'timers'})
        value=self.call('GET',EW[session['region']],path,headers,None,budget)
        if value.get('error') in (401,402,10001):raise AuthExpired()
        if value.get('error')!=0:raise Unsupported()
        return ew_timers(value.get('data',{}).get('params'))

    def refresh_xiaomi(self,s,budget):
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

    def xiaomi_api(self,path,payload,s,budget):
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
        self.controllers=controllers
        self.clock=monotonic
        self.cache={}
        self.fetch_retry={}
        self.refresh_retry={}
        self.refresh_failed=set()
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
        item=self.cache.get(ident)
        if not item or item[0]!=generation:return {}
        _,value,stamp=item
        value=copy.deepcopy(value)
        declaration=self.devices.get(ident)
        provider=declaration.get('provider') if isinstance(declaration,dict) else None
        failed=isinstance(provider,str) and provider in self.refresh_failed
        if 'schedule_updated_at' in value and (failed or self.clock()-stamp>INTERVAL+30):
            value['schedule_status']='cloud_stale'
        return value

    @staticmethod
    def owns(controller,generation):
        return controller.owned() and controller.generation==generation and controller.eligible()

    def budget(self,controller,generation,seconds):
        deadline=self.clock()+seconds
        def remaining():
            left=min(deadline-self.clock(),controller.until-controller.clock()-1)
            if left<=0 or not self.owns(controller,generation):
                raise TimeoutError('Cloud ownership/deadline lost')
            return left
        return remaining

    async def refresh_once(self):
        # One refresh per account on this node, even for several owned devices.
        visited=set()
        for ident,declaration in self.devices.items():
            controller=self.controllers.get(ident)
            if controller is None or not isinstance(declaration,dict):continue
            generation=controller.generation
            if not self.owns(controller,generation):continue
            provider=declaration.get('provider')
            if not isinstance(provider,str):continue
            client=self.clients.get(provider)
            if client is None or provider in visited:continue
            visited.add(provider)
            due,delay=self.refresh_retry.get(provider,(0,FIRST_RETRY))
            if self.clock()<due:continue
            try:
                if client.session.get('expires_at',0)>time.time()+REFRESH_AHEAD:continue
                budget=self.budget(controller,generation,REFRESH_BUDGET)
                budget()
                await asyncio.to_thread(client.refresh,budget)
            except Exception:
                if self.owns(controller,generation):
                    self.refresh_failed.add(provider)
                    self.refresh_retry[provider]=(self.clock()+delay,min(INTERVAL,delay*2))
            else:
                self.refresh_failed.discard(provider)
                self.refresh_retry[provider]=(self.clock()+FIRST_RETRY,FIRST_RETRY)

    async def once(self):
        from toggle_contract import schedules
        for ident,declaration in self.devices.items():
            controller=self.controllers.get(ident)
            if controller is None:continue
            generation=controller.generation
            if not self.owns(controller,generation):continue
            previous_generation,due,delay=self.fetch_retry.get(ident,(None,0,FIRST_RETRY))
            if previous_generation!=generation:
                due,delay=0,FIRST_RETRY
            if self.clock()<due:continue
            budget=self.budget(controller,generation,4)
            status='cloud'
            try:
                budget()
                if not isinstance(declaration,dict):raise Unsupported()
                rows=await asyncio.to_thread(self.clients[declaration['provider']].fetch,declaration,budget)
                budget()
                for row in rows:row.setdefault('timezone',declaration.get('timezone','Asia/Ho_Chi_Minh'))
                value=schedules(dict(timers=rows,schedule_status='cloud',schedule_updated_at=time.time()))
            except AuthExpired:status='cloud_auth_expired'
            except Unsupported:status='cloud_not_supported'
            except Exception:status='cloud_error'
            if not self.owns(controller,generation):continue
            now=self.clock()
            if status=='cloud':
                self.fetch_retry[ident]=(generation,now+INTERVAL,FIRST_RETRY)
            else:
                if status=='cloud_not_supported':
                    delay=INTERVAL
                self.fetch_retry[ident]=(generation,now+delay,min(INTERVAL,delay*2))
                last=self.cache.get(ident)
                if last and last[0]==generation and 'schedule_updated_at' in last[1]:
                    _,value,now=last
                    value=dict(value,schedule_status='cloud_stale')
                else:
                    value={'schedule_status':status}
            self.cache[ident]=(generation,value,now)

    async def run(self,stop):
        async def poll(action):
            while not stop.is_set():
                await action()
                try:await asyncio.wait_for(stop.wait(),1)
                except TimeoutError:pass
        await asyncio.gather(poll(self.once),poll(self.refresh_once))
