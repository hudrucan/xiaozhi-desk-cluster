"""Service-level offline tests. In-process NATS, real Lease, loopback miIO only."""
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

ROOT=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(ROOT/'roles/desk_smart_devices/files'),str(ROOT/'roles/desk_homeassistant/files')]
from controller import Controller
from transport import SharedRPC
from worker import Worker, PREFIX
from service import validate, poll, Metadata, private_json
from protocol import pack,unpack,NODES
from test_draft import KEY,TOKEN,DID,Peer,FakeDriver
spec=importlib.util.spec_from_file_location('smart_devices_acl',ROOT/'roles/desk_smart_devices/files/install_nats.py')
acl=importlib.util.module_from_spec(spec);spec.loader.exec_module(acl)


def config(node='deskb1x'):
    return dict(schema=1,node=node,members=dict(zip(NODES,['10.10.10.11','10.10.10.12','10.10.10.13'])),
                eligible_nodes=list(NODES),write_enabled=False,poll_seconds=5,port=20227,
                bind=dict(zip(NODES,['10.10.10.11','10.10.10.12','10.10.10.13']))[node],key=KEY,
                servers=['nats://10.10.10.11:4222'],nats=dict(user='fake-'+node,password='synthetic'),
                devices=[dict(id='uv',area='aquarium',driver='miio',model='cuco.plug.cp1',ip='192.168.1.9',did=DID)])


class Bus:
    def __init__(self):self.subs=[];self.isolated=set();self.published=[]
    async def connect(self,**kwargs):
        broker=self
        node=kwargs['name'].removeprefix('desk-smart-devices-')
        class Client:
            async def subscribe(self,subject,cb,**limits):broker.subs.append((node,subject,cb))
            async def flush(self,**kwargs):pass
            async def close(self):broker.subs=[s for s in broker.subs if s[0]!=node]
            async def publish(self,subject,data,reply=''):
                if node in broker.isolated:raise ConnectionError()
                broker.published.append((subject,data,reply))
                for target,pattern,callback in list(broker.subs):
                    if target in broker.isolated:
                        if subject.endswith('.control.'+target):raise ConnectionError()
                        continue
                    actual=subject.split('.');wanted=pattern.split('.')
                    if len(actual)==len(wanted) and all(a==b or b=='*' for a,b in zip(actual,wanted)):
                        await callback(types.SimpleNamespace(subject=subject,data=data,reply=reply))
        return Client()


class Cluster(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.now=100.;self.bus=Bus();self.controllers={};self.transports={}
        for node in NODES:
            c=config(node);catalog={};t=SharedRPC(c,catalog,self.bus.connect)
            a=Controller(c,c['devices'][0],t,Path(self.tmp.name)/node,monotonic=lambda:self.now)
            a.worker=Worker('uv',FakeDriver(),a,monotonic=lambda:self.now)
            catalog['uv']=a;self.controllers[node]=a;self.transports[node]=t
            await t.start()

    async def asyncTearDown(self):
        for t in self.transports.values():await t.close()

    async def rounds(self):
        for a in self.controllers.values():await a.reconcile()

    async def test_quarantine_majority_failover_partition_and_terms(self):
        await self.rounds();self.assertFalse(any(a.owned() for a in self.controllers.values()))
        self.now+=17;await self.rounds()
        self.assertEqual([n for n,a in self.controllers.items() if a.owned()],['deskb1x'])
        first=self.controllers['deskb1x'];term=first.term[:];generation=first.generation
        self.now+=2;await self.rounds();self.assertEqual(first.generation,generation)
        self.bus.isolated.add('deskb1x');self.now+=11
        await self.rounds();self.assertFalse(any(a.owned() for a in self.controllers.values()))
        self.now+=6;await self.rounds()
        self.assertEqual([n for n,a in self.controllers.items() if a.owned()],['deskb2x'])
        second=self.controllers['deskb2x'];self.assertGreater(second.term,term)
        # Single isolated voter cannot regain authority even after all cached grants expire.
        for _ in range(10):
            self.now+=2
            await second.reconcile()
            await self.controllers['deskb3x'].reconcile()
        await first.reconcile();self.assertFalse(first.owned())
        self.bus.isolated.clear();await self.rounds()
        self.assertFalse(first.owned());self.assertTrue(second.owned())
        restarted=Controller(config(),config()['devices'][0],self.transports['deskb1x'],Path(self.tmp.name)/'deskb1x',monotonic=lambda:self.now)
        self.assertGreaterEqual(restarted.lease.term,term)
        self.assertEqual(restarted.lease.quarantine,self.now+17)

    async def test_status_batch_coalesces_only_concurrent_reads_with_legacy_fallback(self):
        local,remote=NODES[:2]
        client=self.transports[local];server=self.transports[remote]
        self.controllers[remote].device='uv'
        second=types.SimpleNamespace(device='led',status=lambda: {'observation':{'available':False}},
                                     rpc=lambda action,value,sender: {'legacy':True})
        server.controllers['led']=second
        async def reads():
            return await asyncio.gather(client.call(self.controllers[local],remote,'status',{}),
                                        client.call(second,remote,'status',{}))
        first=await reads()
        self.assertEqual(first[0]['node'],remote)
        self.assertEqual(first[1],second.status())
        self.assertEqual([unpack(message[1],KEY)['action'] for message in self.bus.published
                          if message[0].endswith('.control.'+remote)],['status_batch'])
        del server.controllers['led']  # New batch is rejected, like a mixed-version peer.
        self.bus.published.clear()
        self.assertEqual(await client.call(self.controllers[local],remote,'status',{}),first[0])
        server.controllers['led']=second
        original=server.received
        async def legacy(msg):
            value=unpack(msg.data,KEY)
            if value['action']!='status_batch':
                await original(msg);return
            await server.bus.publish(msg.reply,pack(dict(sender=remote,recipient=local,id=value['id'],
                at=time.time(),ok=False,value={'state':'rejected'}),KEY))
        self.bus.subs=[(n,pattern,legacy if n==remote and pattern.endswith('.control.'+remote)
                        else cb) for n,pattern,cb in self.bus.subs]
        self.bus.published.clear()
        self.assertEqual((await reads())[1],{'legacy':True})
        self.assertCountEqual([unpack(message[1],KEY)['action'] for message in self.bus.published
                               if message[0].endswith('.control.'+remote)],['status_batch','status','status'])

    async def test_only_eligible_103_polls_real_loopback_driver(self):
        for a in self.controllers.values():a.enabled=['deskb3x']
        self.now+=17;await self.rounds()
        self.assertEqual([n for n,a in self.controllers.items() if a.owned()],['deskb3x'])
        peer=Peer();self.addCleanup(peer.close)
        from miio_driver import MiioPlug
        for a in self.controllers.values():
            d=MiioPlug(dict(model='cuco.plug.cp1',ip='127.0.0.1',did=DID),dict(token=TOKEN));d.client=peer.client()
            # Driver BOOTTIME budget uses real clock; inject a real remaining deadline conversion.
            a.worker.driver=d
            a.worker.clock=lambda:self.now
        class OneIteration:
            done=False
            def is_set(self):return self.done
            async def wait(self):self.done=True
        # poll() obtains its deadline with real BOOTTIME; use that same test clock.
        with patch('service.clock',lambda:self.now):
            for a in self.controllers.values():await poll(a,OneIteration())
        self.assertEqual(peer.hellos,1);self.assertEqual(len(peer.requests),1)
        owner=self.controllers['deskb3x'];self.assertTrue(owner.worker.status()['available'])
        before=owner.worker.status()['observed_at'];await owner.reconcile()
        self.assertEqual(owner.worker.status()['observed_at'],before)
        text=json.dumps(owner.public());self.assertNotIn(TOKEN,text);self.assertNotIn('192.168.',text)
        owner.until=self.now
        with patch('service.clock',lambda:self.now):await poll(owner,OneIteration())
        self.assertEqual(len(peer.requests),1);self.assertFalse(owner.worker.status()['available'])

    async def test_signed_rpc_replay_and_all_set_paths_denied(self):
        transport=self.transports['deskb1x']
        def message(action='status',key=KEY,ident='1'*32,reply=None):
            value=dict(sender='deskb2x',recipient='deskb1x',id=ident,at=time.time(),action=action,
                       value=dict(device='uv',request={}))
            return types.SimpleNamespace(subject=PREFIX+'.control.deskb1x',data=pack(value,key),
                                         reply=reply or PREFIX+'.reply.deskb2x.'+ident)
        count=len(self.bus.published)
        await transport.received(message(key='bad'));self.assertEqual(len(self.bus.published),count)
        await transport.received(message(reply='bad'));self.assertEqual(len(self.bus.published),count)
        await transport.received(message());self.assertEqual(len(self.bus.published),count+1)
        await transport.received(message());self.assertEqual(len(self.bus.published),count+1)
        await transport.received(message('set',ident='2'*32))
        result=unpack(self.bus.published[-1][1],KEY)
        self.assertFalse(result['ok']);self.assertEqual(result['value']['state'],'writes_disabled')
        worker=self.controllers['deskb1x'].worker
        self.assertEqual(worker.execute({'action':'set'},1000)['state'],'writes_disabled')
        self.assertFalse(worker.driver.writes)
        # Definition mismatch must not form an election quorum.
        self.controllers['deskb2x'].definition='different'
        self.controllers['deskb3x'].definition='different-again'
        self.now+=20;await self.rounds()
        self.assertFalse(any(a.owned() for a in self.controllers.values()))

    async def test_replay_window_expires_oldest_without_expiring_recent_ids(self):
        server = self.transports['deskb1x']
        def message(number):
            ident = f'{number:032x}'
            value = dict(sender='deskb2x',recipient='deskb1x',id=ident,at=time.time(),
                         action='status',value=dict(device='uv',request={}))
            return types.SimpleNamespace(subject=PREFIX+'.control.deskb1x',data=pack(value,KEY),
                                         reply=PREFIX+'.reply.deskb2x.'+ident)
        started = len(self.bus.published)
        with patch('transport.clock', side_effect=lambda: self.now):
            await server.received(message(1))
            self.now += 10
            await server.received(message(2))
            self.now += 9.99
            await server.received(message(1))
            self.assertEqual(len(self.bus.published),started+2)
            self.now += .02
            await server.received(message(1))
            await server.received(message(2))
            self.assertEqual(len(self.bus.published),started+3)

    def test_public_status_uses_only_current_local_observation_and_fresh_peers(self):
        local, peer = self.controllers['deskb1x'], 'deskb2x'
        local.worker.status = lambda: self.fail('standby read local observation')
        local.status = lambda: self.fail('public view recomputed election status')
        sample = dict(available=True,observed={'power':False},observed_at=1.,fresh_for=2.)
        local.heads_at = self.now
        local.heads = {peer:dict(owned=True,remaining=10.,generation='b'*32,observation=sample)}
        self.assertEqual(local.public()['observed'],{'power':False})
        self.now += 2
        self.assertFalse(local.public()['available'])
        local.term, local.until, local.generation = [1,local.node], self.now+4, 'a'*32
        local.worker.status = lambda: dict(available=True,observed={'power':True},observed_at=2.)
        self.assertIsNone(local.public()['owner'])  # Conflicting unexpired owner heads.
        local.heads.clear()
        self.assertEqual(local.public()['observed'],{'power':True})
        self.now += 4
        self.assertIsNone(local.public()['owner'])

    async def test_service_entrypoint_http_and_clean_stop_without_quorum(self):
        import service
        import http.client
        loop=asyncio.get_running_loop();signals={};servers=[]
        original=service.http.server.HTTPServer
        class LocalServer(original):
            def __init__(self,address,handler):
                assert address==('127.0.0.1',0)
                super().__init__(address,handler);servers.append(self)
        c=config();c.update(bind='127.0.0.1',port=0)
        def register(sig,callback):signals[sig]=callback
        with patch('service.Placement.read_telemetry',return_value={'cpu':0,'memory_available_mib':2048}), \
                patch('service.validate',lambda c:c), patch('service.make_driver',lambda *a:FakeDriver()), \
                patch('service.http.server.HTTPServer',LocalServer),patch.object(loop,'add_signal_handler',register):
            task=asyncio.create_task(service.serve(c,{'uv':{}},Path(self.tmp.name)/'entrypoint',self.bus.connect))
            try:
                for _ in range(100):
                    if servers and signals and len(self.bus.subs)>6:break
                    await asyncio.sleep(.01)
                self.assertTrue(servers)
                address=servers[0].server_address
                def get(path):
                    assert address[0]=='127.0.0.1'
                    conn=http.client.HTTPConnection(*address,timeout=2)
                    try:
                        conn.request('GET',path);response=conn.getresponse()
                        return response.status,response.read()
                    finally:conn.close()
                code,raw=await asyncio.to_thread(get,'/status')
                self.assertEqual(code,200)
                value=json.loads(raw);self.assertFalse(value['write_enabled'])
                self.assertIsNone(value['devices'][0]['owner'])
                self.assertFalse(value['devices'][0]['available'])
                self.assertEqual((await asyncio.to_thread(get,'/other'))[0],404)
                self.assertNotIn('synthetic',raw.decode());self.assertNotIn('192.168.',raw.decode())
                import io,contextlib
                for error,logged in ((BrokenPipeError(),False),(ConnectionResetError(),False),(ValueError('x'),True)):
                    out=io.StringIO()
                    with contextlib.redirect_stderr(out):
                        try:raise error
                        except Exception:servers[0].handle_error(None,('127.0.0.1',1))
                    self.assertEqual('Traceback' in out.getvalue(),logged,error)
                # Production bind validation is tested independently; loopback override is test only.
                import signal
                signals[signal.SIGTERM]()
                await asyncio.wait_for(task,5)
                self.assertEqual(servers[0].fileno(),-1)
            finally:
                if not task.done():
                    import signal
                    signals[signal.SIGTERM]()
                    await task

    async def test_cached_get_never_reads_device_and_freshness_expires(self):
        self.now+=17;await self.rounds()
        owner=self.controllers['deskb1x']
        def forbidden(*a):raise AssertionError('RPC performed device IO')
        owner.worker.driver.read=forbidden
        result=await self.transports['deskb2x'].call(self.controllers['deskb2x'],'deskb1x','get',{})
        self.assertTrue(result['owned']);self.assertFalse(result['observation']['available'])
        self.now+=11;self.assertFalse(owner.public()['available']);self.assertIsNone(owner.public()['owner'])


class Setup(unittest.TestCase):
    def test_config_refuses_enabled_writes_and_unsafe_scope(self):
        validate(config())
        for updates in [dict(write_enabled=True),dict(bind='0.0.0.0'),dict(port=4222),dict(eligible_nodes=[]),dict(poll_seconds=1)]:
            with self.subTest(updates=updates),self.assertRaises(ValueError):validate(dict(config(),**updates))

    def test_optional_labels_validated_without_changing_device_io(self):
        c=config();c['devices'][0]['labels']={'power':'UV Lamp'}
        self.assertIs(validate(c),c)
        for labels in (None,[],{'power':12},{'missing':'Unknown'},{'power':'a'*81},{'power':'bad\nlabel'}):
            c['devices'][0]['labels']=labels
            with self.assertRaisesRegex(ValueError,'capability labels'):validate(c)
        c['devices'][0]['labels']={'power':''}
        self.assertIs(validate(c),c)

    def test_area_required_at_startup_and_in_public_status(self):
        for area in ('aquarium','workshop'):
            c=config();c['devices'][0]['area']=area
            validate(c)
            with tempfile.TemporaryDirectory() as tmp:
                controller=Controller(c,c['devices'][0],None,tmp)
                self.assertEqual(controller.public()['area'],area)
        for area in (None,'garage','Aquarium',False,0,[]):
            c=config();c['devices'][0]['area']=area
            with self.subTest(area=area),self.assertRaises(ValueError):validate(c)
        c=config();c['devices'][0].pop('area')
        with self.assertRaises(ValueError):validate(c)

    def test_private_config_modes_and_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'secret';path.write_text('{}');path.chmod(0o600)
            # Don't require root to run tests: only owner metadata is mocked.
            real=__import__('os').fstat
            def root_stat(fd):
                st=real(fd);values=list(st);values[4]=0
                return __import__('os').stat_result(values)
            with patch('service.os.fstat',root_stat):
                self.assertEqual(private_json(path),{})
                path.chmod(0o644)
                with self.assertRaises(ValueError):private_json(path)
            link=Path(d)/'link';link.symlink_to(path)
            with self.assertRaises(OSError):private_json(link)

    def test_acl_preserves_other_users_idempotence_and_remove(self):
        old='authorization {\n  users: [\n    {user: "existing", password: "synthetic"}\n  ]\n}\n# routes untouched\n'
        users={n:dict(user='aq-'+n,password='synthetic') for n in NODES}
        candidate=acl.candidate(old,users)
        self.assertEqual(acl.candidate(candidate,users),candidate)
        self.assertEqual(acl.candidate(candidate),old)
        for n in NODES:self.assertIn(PREFIX+'.control.'+n,candidate)
        self.assertNotIn('desk.ha.media',candidate)
        for bad in [old+acl.BEGIN,old+acl.END+acl.BEGIN]:
            with self.assertRaises(ValueError):acl.candidate(bad,users)
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'nats.conf';p.write_text(old)
            calls=[]
            def run(argv,**kwargs):
                calls.append(argv)
                if argv[0]=='systemctl' and sum(x[0]=='systemctl' for x in calls)==1:
                    # Simulate an unrelated addition before reload fails.
                    p.write_text(p.read_text()+'# concurrent unrelated addition\n')
                    raise RuntimeError('reload failed')
            with self.assertRaises(RuntimeError):acl.apply(p,users,run)
            self.assertEqual(p.read_text(),old+'# concurrent unrelated addition\n')
            self.assertEqual(sum(x[0]=='systemctl' for x in calls),2)
            p.write_text(old)
            def invalid(*args,**kwargs):raise RuntimeError('invalid candidate')
            with self.assertRaises(RuntimeError):acl.apply(p,users,invalid)
            self.assertEqual(p.read_text(),old)

    def test_http_stalled_snapshot_is_unknown(self):
        import http.client
        import http.server
        import threading
        class C:
            def public(self):return dict(device='uv',owner='deskb1x',generation='a'*32,
                                        available=True,state='available',observed_at=123.,observed={'power':False})
        metadata=Metadata();metadata.update({"uv":C()});metadata.at-=4
        server=http.server.HTTPServer(('127.0.0.1',0),metadata.handler())
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            address=server.server_address;self.assertEqual(address[0],'127.0.0.1')
            conn=http.client.HTTPConnection(*address,timeout=2)
            try:
                conn.request('GET','/status');value=json.loads(conn.getresponse().read())
            finally:conn.close()
            device=value['devices'][0]
            self.assertFalse(device['available']);self.assertIsNone(device['owner'])
            self.assertEqual(device['observed'],{});self.assertIsNone(device['observed_at'])
        finally:
            server.shutdown();thread.join();server.server_close()

    def test_metadata_refresh_runs_only_on_status_request(self):
        from io import BytesIO
        metadata=Metadata()
        calls=[]
        class Handler:
            path='/not-status'
            wfile=BytesIO()
            def send_error(self,code): self.code=code
            def send_response(self,code): self.code=code
            def send_header(self,*args): pass
            def end_headers(self): pass
        h=Handler()
        serve=metadata.handler(lambda: (calls.append(True),metadata.update({}))).do_GET
        self.assertEqual(calls,[])
        serve(h);self.assertEqual(h.code,404);self.assertEqual(calls,[])
        h.path='/status';serve(h)
        self.assertEqual(h.code,200);self.assertEqual(calls,[True])
        self.assertEqual(json.loads(h.wfile.getvalue())['devices'],[])

    def test_metadata_payload_has_no_private_definitions(self):
        class C:
            def public(self):return dict(device='uv',owner=None,available=False,observed_at=None,generation=None)
        metadata=Metadata();metadata.update({'uv':C()})
        value=json.loads(metadata.payload)
        self.assertFalse(value['write_enabled'])
        self.assertEqual(set(value['devices'][0]),{'device','owner','available','observed_at','generation'})


if __name__=='__main__':unittest.main()
