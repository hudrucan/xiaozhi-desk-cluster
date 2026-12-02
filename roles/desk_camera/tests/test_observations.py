import asyncio
import copy
import json
import pathlib
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]/'files'))
import observation_contract as c
import observation_worker as w

W='tapo_c222_163';G='a'*32

def data():
    result={k:[False]*n for k,n in c.COUNTS.items()}
    result['getDeviceInfo']=[{'device_info':{'basic_info':{'model':'C222','device_type':'SMART.IPCAMERA'}}}]
    return result

def request(after=None):return dict(version=1,workload=W,generation=G,after=after)
def value():return dict(version=1,workload=W,generation=G,state='ready',snapshot='b'*32,observed_at=time.time(),channels=[],data=data())

class ContractTests(unittest.TestCase):
    def test_firmware_private_key_is_redacted_not_fatal(self):
        raw=data();raw['getSdCardStatus']=[{'harddisk_manage':{'hd_info':[{'hd_info_1':{'status':'normal','password':'x','Local_Key':'y'}}]}}]+[False]*(c.COUNTS['getSdCardStatus']-1)
        with self.assertRaisesRegex(ValueError,'private field'):c.batch(copy.deepcopy(raw))
        clean=c.batch(c.redact(raw))
        self.assertEqual(clean['getSdCardStatus'][0]['harddisk_manage']['hd_info'][0]['hd_info_1'],{'status':'normal'})
        self.assertIn('password',raw['getSdCardStatus'][0]['harddisk_manage']['hd_info'][0]['hd_info_1'])

    def test_pinned_batch_and_scope(self):
        self.assertEqual(sum(c.COUNTS.values()),87);self.assertEqual(len(c.COUNTS),82)
        c.batch(data());c.read_request(dict(method='multipleRequest',params={'requests':c.READ_REQUESTS}))
        c.snapshot(value(),request(),time.time())
    def test_writes_handles_unknown_nested_rpc_and_changed_read_parameters_rejected(self):
        for operation in ('setCruise','setLensMaskConfig','getUserID','controlChild','get','multipleRequest'):
            with self.assertRaises(ValueError):c.read_request(dict(method='multipleRequest',params={'requests':[{'method':operation}]}))
        item=copy.deepcopy(c.READ_REQUESTS[0]);item['params']={'other':'all'}
        with self.assertRaises(ValueError):c.read_request(dict(method='multipleRequest',params={'requests':[item]}))
        with self.assertRaises(ValueError):c.read_request({'method':'getDeviceInfo'})
    def test_snapshot_cannot_cross_generation_workload_refresh_or_age(self):
        for key,replacement in (('generation','c'*32),('workload','tapo_c222_160'),('observed_at',time.time()-3),('snapshot','opaque'),('version',True)):
            v=value();v[key]=replacement
            with self.assertRaises(ValueError):c.snapshot(v,request(),time.time())
        with self.assertRaises(ValueError):c.snapshot(value(),request('b'*32),time.time())
    def test_no_private_data_or_unbounded_response(self):
        for k in ('password','user_id','playerID','stok','local_key','authorization'):
            v=data();v['getDeviceInfo'][0][k]='private'
            with self.assertRaises(ValueError):c.batch(v)
        v=data();v['extra']=False
        with self.assertRaises(ValueError):c.batch(v)
        v=data();v['getLedStatus']*=2
        with self.assertRaises(ValueError):c.batch(v)
        for v in (float('nan'),{'large':['x'*1025]},[[[[[[[[[[[[[0]]]]]]]]]]]]]):
            with self.assertRaises(ValueError):c.safe_tree(v)
    def test_policy_is_explicit_and_validated(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'policy';self.assertEqual(c.policy(p),frozenset())
            p.write_text('{"version":1,"workloads":["'+W+'"]}');self.assertEqual(c.policy(p),{W})
            p.write_text('{"version":1,"workloads":["unknown"]}')
            with self.assertRaises(ValueError):c.policy(p)

class Transport:
    method='pytapo'
    def __init__(self):self.calls=[];self.during=lambda:None
    def _request(self,*args,**kwargs):self.calls.append(kwargs);self.during();return {}
class SDK:
    def __init__(self,*args,**kwargs):
        self.transport=Transport();self.userID=False
        self.performRequest(dict(method='multipleRequest',params={'requests':[next(r for r in c.READ_REQUESTS if r['method']=='getDeviceInfo')]}))
    def performRequest(self,v,*args,**kwargs):return self.transport._request('POST','camera',timeout=99)
    def executeFunction(self,method,*args):
        # Mirror SDK -64303 fallback: a read error tries an implicit write.
        return self.performRequest(dict(method='multipleRequest',params={'requests':[{'method':'setCruise','params':{'enabled':False}}]}))
    def close(self):pass
class GuardTests(unittest.TestCase):
    def setUp(self):
        self.current=(G,10)
        self.stack=__import__('contextlib').ExitStack();self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(w,'lease',side_effect=lambda _:self.current))
        self.stack.enter_context(patch.object(w,'policy',return_value={W}))
        self.stack.enter_context(patch.dict(sys.modules,{'pytapo':types.SimpleNamespace(Tapo=SDK)}))
        self.client=w.create_client(W,G,dict(ip_address=c.HOSTS[W],cloud_password='test'),time.monotonic()+6)
    def test_login_has_bounded_transport_and_never_allocates_media(self):
        self.assertFalse(self.client.userID);self.assertEqual(self.client.transport.calls,[{'timeout':(1,3)}])
        for method in (self.client.getUserID,self.client.getMediaSession):
            with self.assertRaises(ValueError):method()
    def test_sdk_implicit_write_fallback_cannot_reach_transport(self):
        with self.assertRaises(ValueError):self.client.executeFunction('getDeviceInfo',{})
        self.assertEqual(len(self.client.transport.calls),1)
    def test_unaudited_transport_cannot_be_armed(self):
        self.client._bounded_observation=False;self.client.transport.method='tpap'
        with self.assertRaises(ValueError):self.client.performRequest(dict(method='multipleRequest',params={'requests':[c.READ_REQUESTS[0]]}))
        self.assertEqual(len(self.client.transport.calls),1)
    def test_permit_expiration_generation_and_deadline_are_fail_closed(self):
        v=dict(method='multipleRequest',params={'requests':[c.READ_REQUESTS[0]]})
        for current in (None,(G,2.9),('c'*32,10)):
            self.current=current
            with self.assertRaises(ValueError):self.client.performRequest(v)
        self.current=(G,10);self.client._deadline=time.monotonic()-1
        with self.assertRaises(ValueError):self.client.performRequest(v)
        self.client._deadline=time.monotonic()+6;self.client.transport.during=lambda:setattr(self,'current',None)
        with self.assertRaises(ValueError):self.client.performRequest(v)

class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.worker=w.Observations();self.active={W:G}
        self.scope=patch.object(self.worker,'scope',side_effect=lambda:self.active.copy());self.scope.start();self.addCleanup(self.scope.stop)
    async def test_pending_coalesces_and_old_generation_never_escapes(self):
        self.assertEqual(self.worker.handle(request())['state'],'pending')
        self.worker.values[W]=value();self.assertEqual(self.worker.handle(request())['state'],'ready')
        self.assertEqual(self.worker.handle(request('b'*32))['state'],'pending')
        self.active={W:'c'*32};self.assertEqual(self.worker.handle(request())['state'],'unavailable')
    async def test_cached_read_does_not_wait_for_media_or_sdk(self):
        self.worker.values[W]=value()
        with patch.object(self.worker,'read',side_effect=AssertionError('No synchronous camera I/O')):
            self.assertEqual(self.worker.handle(request())['state'],'ready')
    async def test_standby_never_constructs_sdk(self):
        self.active={};self.worker.start()
        with patch.object(self.worker,'read',side_effect=AssertionError('Standby login')):
            await asyncio.sleep(.02);await self.worker.stop()
        self.assertFalse(self.worker.values)
    async def test_single_lane_continues_without_core_and_discards_revoked_results(self):
        seen=[]
        def read(workload,generation):seen.append(workload);self.active={};return value()
        with patch.object(self.worker,'read',side_effect=read):
            self.worker.start();await asyncio.sleep(.04);await self.worker.stop()
        self.assertEqual(seen,[W]);self.assertFalse(self.worker.values)
    async def test_errors_backoff_cannot_be_bypassed_by_core_polling(self):
        self.worker.errors[W]=3;self.worker.due[W]=time.monotonic()+60;due=self.worker.due[W]
        for _ in range(20):self.worker.handle(request())
        self.assertEqual(self.worker.due[W],due)
if __name__=='__main__':unittest.main()

class SlowLoginTests(unittest.TestCase):
    def test_fifteen_second_login_has_separate_read_budget_and_reuses_generation(self):
        now=[0.];created=[];calls=[];closed=[];held=[(G,10)]
        class SlowSDK(SDK):
            def __init__(self,*args,**kwargs):
                created.append(self);self.transport=Transport()
                def slow(*args,**kwargs):
                    calls.append(kwargs);now[0]+=1
                    return {}
                self.transport._request=slow
                for _ in range(15):self.performRequest(dict(method='multipleRequest',params={'requests':[c.READ_REQUESTS[0]]}))
            def getAllChnInfo(self):self.guard();return {'system':{'chn_info':[]}}
            def getMost(self,*args):self.guard();return data()
            def close(self):closed.append(self)
        fake_time=types.SimpleNamespace(monotonic=lambda:now[0],time=time.time)
        secrets=json.dumps({W:dict(ip_address=c.HOSTS[W],cloud_password='test')})
        with patch.object(w,'time',fake_time),patch.object(w,'lease',side_effect=lambda _:held[0]),patch.object(w,'policy',return_value={W}),patch.dict(sys.modules,{'pytapo':types.SimpleNamespace(Tapo=SlowSDK)}),patch.object(pathlib.Path,'read_bytes',return_value=secrets.encode()):
            worker=w.Observations();self.assertEqual(worker.read(W,G)['state'],'ready')
            self.assertEqual(now[0],15);self.assertEqual(len(created),1)
            self.assertTrue(all(call['timeout']==(1,3) for call in calls))
            self.assertEqual(worker.read(W,G)['state'],'ready');self.assertEqual(len(created),1)
            held[0]=('c'*32,10)
            with self.assertRaisesRegex(ValueError,'lease or deadline'):worker.read(W,G)
            self.assertEqual(len(calls),15)

    def test_revocation_during_constructor_closes_without_followup_requests(self):
        held=[(G,10)];calls=[];closed=[]
        class RevokedSDK(SDK):
            def __init__(self,*a,**k):
                self.transport=Transport()
                def revoke(*a,**k):calls.append(1);held[0]=None;return {}
                self.transport._request=revoke
                self.performRequest(dict(method='multipleRequest',params={'requests':[c.READ_REQUESTS[0]]}))
                raise AssertionError('Must not continue after revoked HTTP')
            def close(self):closed.append(1)
        with patch.object(w,'lease',side_effect=lambda _:held[0]),patch.object(w,'policy',return_value={W}),patch.dict(sys.modules,{'pytapo':types.SimpleNamespace(Tapo=RevokedSDK)}):
            with self.assertRaisesRegex(ValueError,'lease or deadline'):w.create_client(W,G,dict(ip_address=c.HOSTS[W],cloud_password='test'),time.monotonic()+20)
        self.assertEqual(calls,[1]);self.assertEqual(closed,[1])

class IsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_slow_camera_never_blocks_other_owned_camera_or_shutdown_drain(self):
        import threading
        slow='tapo_c222_160';fast=W;active={slow:G,fast:G}
        worker=w.Observations();entered=threading.Event();release=threading.Event()
        def read(workload,generation):
            if workload==slow:
                entered.set()
                if not release.wait(3):raise AssertionError('Test read did not drain')
            result=value();result['workload']=workload;return result
        with patch.object(worker,'scope',side_effect=lambda:active.copy()),patch.object(worker,'read',side_effect=read):
            worker.start()
            try:
                for _ in range(100):
                    if entered.is_set() and fast in worker.values:break
                    await asyncio.sleep(.01)
                self.assertTrue(entered.is_set());self.assertIn(fast,worker.values)
                self.assertEqual(worker.handle(request())['state'],'ready')
                active.pop(slow);stopping=asyncio.create_task(worker.stop());await asyncio.sleep(.01)
                self.assertFalse(stopping.done())
                release.set();await asyncio.wait_for(stopping,2)
                self.assertNotIn(slow,worker.values)
            finally:
                release.set();await worker.stop()

class ShutdownGuardTests(unittest.TestCase):
    def test_stop_during_login_fences_the_next_request_and_closes_client(self):
        worker=w.Observations();closed=[];calls=[]
        class StoppingSDK(SDK):
            def __init__(self,*args,**kwargs):
                self.transport=Transport()
                def stop(*a,**k):calls.append(1);worker.stopping=True;return {}
                self.transport._request=stop
                self.performRequest(dict(method='multipleRequest',params={'requests':[c.READ_REQUESTS[0]]}))
                raise AssertionError('Second HTTP request must not run')
            def close(self):closed.append(1)
        secret=json.dumps({W:dict(ip_address=c.HOSTS[W],cloud_password='test')}).encode()
        with patch.object(w,'lease',return_value=(G,10)),patch.object(w,'policy',return_value={W}),patch.dict(sys.modules,{'pytapo':types.SimpleNamespace(Tapo=StoppingSDK)}),patch.object(pathlib.Path,'read_bytes',return_value=secret):
            with self.assertRaisesRegex(ValueError,'lease or deadline'):worker.read(W,G)
        self.assertEqual(calls,[1]);self.assertEqual(closed,[1]);self.assertFalse(worker.clients)
