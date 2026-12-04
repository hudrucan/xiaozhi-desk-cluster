"""Synthetic cloud replies only: authentication refresh, read boundary and owner isolation."""
import asyncio
import base64
import hashlib
import hmac
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs
ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'roles/desk_smart_devices/files'),str(ROOT/'roles/desk_homeassistant/files')]
import cloud_schedules as c
from toggle_contract import schedules


class Cloud(unittest.TestCase):
    def test_ewelink_read_endpoint_refresh_and_per_outlet_projection(self):
        calls=[];saved=[]
        def request(method,host,path,headers,body,budget):
            budget();calls.append((method,host,path,body))
            if path=='/v2/user/refresh':
                self.assertEqual(json.loads(body),{'rt':'refresh'})
                value=dict(error=0,data=dict(at='new',rt='next'))
            else:
                self.assertEqual(method,'GET');self.assertEqual(headers['Authorization'],'Bearer new')
                self.assertIn('params=timers',path)
                value=dict(error=0,data=dict(params=dict(timers=[dict(type='repeat',at='0 2 * * *',enabled=1,
                    do=dict(switches=[dict(outlet=0,switch='on'),dict(outlet=3,switch='off')]),secret='hidden')])))
            return json.dumps(value).encode(),[]
        client=c.Client('ewelink',dict(region='as',at='old',rt='refresh',appid='app',expires_at=0),request,saved.append)
        client.refresh(lambda:3)
        rows=client.fetch(dict(deviceid='100'),lambda:3)
        self.assertEqual([r['channel'] for r in rows],['channel_1','channel_4'])
        self.assertEqual(rows[0]['timezone'],'UTC');self.assertEqual(rows[1]['action'],'off')
        self.assertEqual(saved[0]['rt'],'next');self.assertNotIn('hidden',json.dumps(rows))
        self.assertEqual([a[0] for a in calls],['POST','GET'])

    def test_unsupported_and_expired_are_not_empty_schedules(self):
        for error,exception in ((401,c.AuthExpired),(10001,c.AuthExpired),(400,c.Unsupported)):
            client=c.Client('ewelink',dict(region='as',at='a',rt='r',appid='x',expires_at=time.time()+1000),
                lambda *args:(json.dumps(dict(error=error)).encode(),[]))
            with self.assertRaises(exception):client.fetch(dict(deviceid='x'),lambda:3)
        self.assertEqual(c.ew_timers({'timers':[]}),[])
        with self.assertRaises(c.Unsupported):c.ew_timers({})

    def test_xiaomi_encrypted_read_request_and_refresh(self):
        saved=[];calls=[];security=base64.b64encode(b'0123456789abcdef').decode()
        def request(method,host,path,headers,body,budget):
            calls.append((method,host,path));budget()
            if host=='account.xiaomi.com':
                self.assertNotIn('password',headers['Cookie'])
                return b'&&&START&&&'+json.dumps(dict(ssecurity=security,location='https://sts.api.io.mi.com/sts?x=1')).encode(),[]
            if path.startswith('/sts'):
                return b'', [('Set-Cookie','serviceToken=new; Secure; HttpOnly')]
            self.assertEqual((method,path),('POST','/app/scene/list'))
            fields={k:v[0] for k,v in parse_qs(body.decode()).items()}
            key=hashlib.sha256(base64.b64decode(security)+base64.b64decode(fields['_nonce'])).digest()
            data=json.loads(c.rc4(key,base64.b64decode(fields['data'])))
            self.assertEqual(data,{'st_id':8,'did':'460526654','identify':''})
            self.assertIn('serviceToken=new',headers['Cookie'])
            response=dict(code=0,result={'scene':dict(setting=dict(enable_timer=1,enable_timer_on=1,on_time='0 7 * * *',
                enable_timer_off=0,off_time='0 21 * * *',off_filter='holiday'))})
            return base64.b64encode(c.rc4(key,json.dumps(response).encode())),[]
        client=c.Client('xiaomi',dict(region='cn',user_id='user',pass_token='pass',expires_at=0),request,saved.append)
        client.refresh(lambda:3)
        rows=client.fetch(dict(did='460526654'),lambda:3)
        self.assertTrue(rows[0]['enabled']);self.assertFalse(rows[1]['enabled'])
        self.assertEqual(rows[1]['repeat'],'unsupported_calendar');self.assertEqual(len(calls),3)
        countdown=c.mi_timers([dict(setting=dict(enable_timer=True,enable_timer_on=True,
            timer_type='1',on_time='0 7 * * *'))])
        self.assertEqual(countdown[0]['repeat'],'unsupported_countdown')
        self.assertEqual(saved[0]['service_token'],'new')
        # Published RC4 test vector after the specified 1024-byte discard.
        self.assertEqual(c.rc4(bytes.fromhex('0102030405'),bytes(16)).hex(),'30abbcc7c20b01609f23ee2d5f6bb7df')

    def test_transport_rejects_mutation_redirect_host_and_oversize_without_network(self):
        denied=[('POST',c.EW['as'],'/v2/device/thing/status'),('POST','openapi.tuyacn.com','/v1.0/devices/a/timers'),
                ('GET','evil.example','/'),('POST',c.MI['cn'],'/app/scene/edit')]
        with patch.object(c.http.client,'HTTPSConnection',side_effect=AssertionError('No socket')):
            for method,host,path in denied:
                with self.assertRaises(ValueError):c.HTTPS()(method,host,path)
        class Response:
            status=200
            def read1(self,n):return b'X'*n
        connection=types.SimpleNamespace(sock=types.SimpleNamespace(settimeout=lambda n:None),request=lambda *a,**kw:None,
            getresponse=lambda:Response(),close=lambda:None)
        with patch.object(c.http.client,'HTTPSConnection',return_value=connection):
            with self.assertRaisesRegex(ValueError,'too large'):c.HTTPS()('POST',c.MI['cn'],'/app/scene/list')
        client=c.Client('xiaomi',dict(region='cn',user_id='u',pass_token='p'),
            lambda *a:(b'{"ssecurity":"x","location":"https://evil.example/sts"}',[]))
        with self.assertRaises(c.AuthExpired):client.refresh(lambda:3)

    def test_server_expiry_hands_off_to_refresh_and_corrupt_cache_keeps_local_start(self):
        calls=[]
        def request(method,host,path,headers,body,budget):
            calls.append(path)
            if path=='/v2/user/refresh':value=dict(error=0,data=dict(at='new',rt='next'))
            elif headers['Authorization']=='Bearer old':value=dict(error=401)
            else:value=dict(error=0,data=dict(params=dict(timers=[])))
            return json.dumps(value).encode(),[]
        client=c.Client('ewelink',dict(region='as',at='old',rt='r',appid='a',expires_at=time.time()+1000),request)
        with self.assertRaises(c.AuthExpired):client.fetch(dict(deviceid='a'),lambda:3)
        with self.assertRaises(c.AuthExpired):client.fetch(dict(deviceid='a'),lambda:3)
        self.assertEqual(len(calls),1)
        client.refresh(lambda:3)
        self.assertEqual(client.fetch(dict(deviceid='a'),lambda:3),[])
        self.assertEqual(len(calls),3);self.assertEqual(calls[1],'/v2/user/refresh')
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/'cloud-ewelink.json').write_text('broken')
            cloud=c.CloudSchedules({},dict(accounts={'ewelink':dict(region='as')}),tmp)
            self.assertEqual(cloud.clients['ewelink'].session,{'region':'as'})
            self.assertEqual(c.CloudSchedules({},{'devices':None,'accounts':None},tmp).devices,{})

    def test_projection_limits_and_secret_stripping(self):
        value=schedules(dict(timers=[dict(type='repeat',at='0 7 * * *',repeat='cron',enabled=True,action='on',
            channel='channel_1',timezone='Asia/Ho_Chi_Minh',token='private')]*40,schedule_status='cloud',schedule_updated_at=12))
        self.assertLessEqual(len(value['timers']),16);self.assertTrue(value['timers_truncated'])
        self.assertLess(len(json.dumps(value)),3500);self.assertNotIn('private',json.dumps(value))
        self.assertEqual(value['schedule_status'],'cloud');self.assertEqual(value['schedule_updated_at'],12)

    def test_login_atomic_save_preserves_other_secrets_and_refuses_race_or_permissions(self):
        spec=importlib.util.spec_from_file_location('cloud_login_test',ROOT/'scripts/smart-devices-cloud-login.py')
        login=importlib.util.module_from_spec(spec);spec.loader.exec_module(login)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'vars.yml';path.write_text('{"unrelated":{"token":"preserve"}}');path.chmod(0o600)
            before=path.read_bytes();login.save(path,'tuya',dict(access_secret='new'),{'plug':{'provider':'tuya'}},before)
            value=json.loads(path.read_bytes());self.assertEqual(value['unrelated'],{'token':'preserve'})
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            with self.assertRaises(ValueError):login.save(path,'tuya',{}, {},before)
            path.chmod(0o644)
            with self.assertRaises(ValueError):login.save(path,'tuya',{}, {},path.read_bytes())
            path.unlink();path.symlink_to(Path(tmp)/'missing')
            with self.assertRaises(ValueError):login.save(path,'tuya',{}, {},b'{}')


class Owners(unittest.IsolatedAsyncioTestCase):
    async def test_one_of_three_owners_cadence_generation_loss_and_stale_errors(self):
        clock=[100.];requests=[];active=[0]
        class Controller:
            generation='a'*32;until=1000
            def __init__(self,node):self.node=node
            def owned(self):return self.node==active[0]
            def eligible(self):return True
            def clock(self):return clock[0]
        credentials=dict(accounts=dict(ewelink=dict(region='as',at='a',rt='r',appid='app',expires_at=time.time()+2000)),
            devices=dict(plug=dict(provider='ewelink',deviceid='x')))
        def request(*args):requests.append(args[:3]);return b'{"error":0,"data":{"params":{"timers":[]}}}',[]
        with tempfile.TemporaryDirectory() as tmp:
            nodes=[c.CloudSchedules({'plug':Controller(i)},credentials,tmp,request,lambda:clock[0]) for i in range(3)]
            for node in nodes:await node.once()
            self.assertEqual(len(requests),1);self.assertEqual(nodes[0].metadata('plug','a'*32)['timers'],[])
            clock[0]=699
            await nodes[0].once();self.assertEqual(len(requests),1)
            clock[0]=700;await nodes[0].once();self.assertEqual(len(requests),2)
            active[0]=1;await nodes[1].once();self.assertEqual(len(requests),3)
            nodes[1].controllers['plug'].generation='b'*32
            self.assertEqual(nodes[1].metadata('plug','b'*32),{})
            def lost(*args):active[0]=2;return request(*args)
            nodes[1].clients['ewelink'].request=lost
            await nodes[1].once();self.assertEqual(nodes[1].metadata('plug','b'*32),{})
            active[0]=1;clock[0]=1331
            self.assertEqual(nodes[1].metadata('plug','a'*32)['schedule_status'],'cloud_stale')
            # Expired auth doesn't call or invalidate any local device driver.
            nodes[1].controllers['plug'].until=3000
            nodes[1].clients['ewelink'].request=lambda *args:(_ for _ in ()).throw(c.AuthExpired())
            await nodes[1].once()
            self.assertEqual(nodes[1].metadata('plug','b'*32),{'schedule_status':'cloud_auth_expired'})

    async def test_cloud_wait_does_not_take_device_io_lane(self):
        import threading
        started=threading.Event();finish=threading.Event()
        ctl=types.SimpleNamespace(generation='a'*32,until=9999,clock=lambda:1,owned=lambda:True,eligible=lambda:True)
        def request(*args):started.set();finish.wait(1);return b'{"error":0,"data":{"params":{"timers":[]}}}',[]
        credentials=dict(accounts={'ewelink':dict(region='as',at='a',rt='r',appid='x',expires_at=time.time()+1000)},
            devices={'plug':dict(provider='ewelink',deviceid='x')})
        with tempfile.TemporaryDirectory() as tmp:
            cloud=c.CloudSchedules({'plug':ctl},credentials,tmp,request)
            task=asyncio.create_task(cloud.once())
            for _ in range(100):
                if started.is_set():break
                await asyncio.sleep(.001)
            self.assertTrue(started.is_set());self.assertFalse(task.done())
            # Event-loop heartbeat/local polling continues while the HTTPS thread is blocked.
            await asyncio.sleep(.001);finish.set();await task

    async def test_proactive_xiaomi_refresh_uses_separate_budget_and_old_session_still_reads(self):
        import threading

        class FakeTime:
            now=100.
            @staticmethod
            def time():return FakeTime.now+10000

        ctl=types.SimpleNamespace(generation='g',until=110,clock=lambda:FakeTime.now,
                                  owned=lambda:True,eligible=lambda:True)
        security=base64.b64encode(b'0123456789abcdef').decode()
        creds=dict(accounts={'xiaomi':dict(region='cn',user_id='u',pass_token='p',
            service_token='old',ssecurity=security,expires_at=FakeTime.time()+3601)},
            devices={'plug':dict(provider='xiaomi',did=1)})
        started=threading.Event()
        release=threading.Event()
        calls=[]
        def request(method,host,path,headers,body,budget):
            calls.append((method,host))
            budget()
            if host=='account.xiaomi.com':
                self.assertGreater(budget(),4)
                started.set()
                if not release.wait(2):raise AssertionError('Read must finish during refresh')
                FakeTime.now+=5
                return json.dumps(dict(ssecurity=security,location='https://sts.api.io.mi.com/sts')).encode(),[]
            if host==c.MI_STS:
                return b'', [('Set-Cookie','serviceToken=new; Secure')]
            self.assertIn('serviceToken=old',headers['Cookie'])
            fields=parse_qs(body.decode())
            key=hashlib.sha256(base64.b64decode(security)+base64.b64decode(fields['_nonce'][0])).digest()
            return base64.b64encode(c.rc4(key,b'{"code":0,"result":[]}')),[]

        with tempfile.TemporaryDirectory() as tmp, patch.object(c,'time',FakeTime):
            cloud=c.CloudSchedules({'plug':ctl},creds,tmp,request,lambda:FakeTime.now)
            await cloud.refresh_once()
            self.assertEqual(calls,[])
            FakeTime.now+=2
            task=asyncio.create_task(cloud.refresh_once())
            try:
                for _ in range(100):
                    if started.is_set():break
                    await asyncio.sleep(.001)
                self.assertTrue(started.is_set())
                await asyncio.wait_for(cloud.once(),1)
                self.assertEqual(cloud.metadata('plug','g')['schedule_status'],'cloud')
            finally:
                release.set()
                await task
            self.assertEqual([host for _,host in calls],['account.xiaomi.com',c.MI['cn'],c.MI_STS])
            self.assertEqual(cloud.clients['xiaomi'].session['service_token'],'new')
            self.assertEqual(cloud.metadata('plug','g')['schedule_status'],'cloud')

    async def test_refresh_and_read_errors_keep_timers_and_retry_with_backoff(self):
        from unittest.mock import Mock

        now=[100.]
        ctl=types.SimpleNamespace(generation='g',until=10000,clock=lambda:now[0],
                                  owned=lambda:True,eligible=lambda:True)
        credentials=dict(accounts={'ewelink':dict(region='as',at='a',rt='r',appid='app',expires_at=time.time()+900)},
            devices={'plug':dict(provider='ewelink',deviceid='x')})
        timer=dict(type='repeat',enabled=1,at='0 2 * * *',do=dict(switch='on'))
        def request(method,*args):
            if method=='POST':raise TimeoutError()
            return json.dumps(dict(error=0,data=dict(params=dict(timers=[timer])))).encode(),[]
        request_mock=Mock(side_effect=request)
        with tempfile.TemporaryDirectory() as tmp:
            cloud=c.CloudSchedules({'plug':ctl},credentials,tmp,request_mock,lambda:now[0])
            await cloud.once()
            fresh=cloud.metadata('plug','g')
            self.assertEqual(fresh['schedule_status'],'cloud')
            await cloud.refresh_once()
            stale=dict(fresh,schedule_status='cloud_stale')
            self.assertEqual(cloud.metadata('plug','g'),stale)
            now[0]=129
            await cloud.refresh_once()
            self.assertEqual(request_mock.call_count,2)
            now[0]=130
            await cloud.refresh_once()
            self.assertEqual(request_mock.call_count,3)
            now[0]=189
            await cloud.refresh_once()
            self.assertEqual(request_mock.call_count,3)
            now[0]=190
            await cloud.refresh_once()
            self.assertEqual(request_mock.call_count,4)

            client=cloud.clients['ewelink']
            client.fetch=Mock(side_effect=c.AuthExpired)
            now[0]=700
            await cloud.once()
            self.assertEqual(cloud.metadata('plug','g'),stale)
            for delay in (30,60,120,240,480,600,600):
                before=client.fetch.call_count
                now[0]+=delay-1
                await cloud.once()
                self.assertEqual(client.fetch.call_count,before)
                now[0]+=1
                await cloud.once()
                self.assertEqual(client.fetch.call_count,before+1)
                self.assertEqual(cloud.metadata('plug','g'),stale)
            ctl.generation='new'
            self.assertEqual(cloud.metadata('plug','new'),{})
            await cloud.once()
            self.assertEqual(cloud.metadata('plug','new'),{'schedule_status':'cloud_auth_expired'})
            request_mock.side_effect=lambda method,*a:(b'{"error":0,"data":{"at":"new","rt":"next"}}',[])
            await cloud.refresh_once()
            self.assertEqual(client.session['at'],'new','eWeLink renewal should recover after backoff')
            client.fetch=Mock(return_value=[])
            now[0]+=30
            await cloud.once()
            self.assertEqual(cloud.metadata('plug','new')['timers'],[])
            self.assertEqual(cloud.metadata('plug','new')['schedule_status'],'cloud')
