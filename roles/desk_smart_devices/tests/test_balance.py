"""Three real Lease voters and signed fake-NATS transport; no device/network IO."""
import asyncio
import copy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from test_service import config,Bus,SharedRPC,Controller,NODES,FakeDriver,Worker
from placement import Placement


class Balance(unittest.IsolatedAsyncioTestCase):
    async def make_cluster(self, count, pressure=(0,0,0), reverse=False):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.now=100.;self.bus=Bus();self.nodes={};self.transports=[];self.placements={}
        for index,node in enumerate(NODES):
            c=config(node)
            c['devices']=[dict(c['devices'][0],id='device_'+str(i)) for i in range(count)]
            if reverse and index%2:c['devices'].reverse()
            catalog={};transport=SharedRPC(c,catalog,self.bus.connect)
            placement=Placement(c,catalog,lambda:self.now)
            placement.update({'cpu':pressure[index],'memory_available_mib':2048})
            self.placements[node]=placement
            for d in c['devices']:
                a=Controller(c,d,transport,Path(tmp.name)/node,lambda:self.now,placement)
                a.worker=Worker(d['id'],FakeDriver(),a,monotonic=lambda:self.now)
                catalog[d['id']]=a
            self.nodes[node]=catalog;self.transports.append(transport)
            await transport.start()
        self.addAsyncCleanup(self.close_transports)

    async def close_transports(self):
        for t in self.transports:await t.close()

    def owners(self, device):
        return [node for node,catalog in self.nodes.items() if catalog[device].owned()]

    def assert_safe(self):
        for device in self.nodes[NODES[0]]:self.assertLessEqual(len(self.owners(device)),1)

    async def rounds(self, count=1):
        for _ in range(count):
            self.now+=2
            # No pressure drift; exercise the controller's live slots, not stale telemetry.
            for p in self.placements.values():
                p.update({'cpu':p.cpu,'memory_available_mib':2048})
            async def run(a):
                await a.reconcile();self.assert_safe()
            await asyncio.gather(*(run(a) for node,catalog in self.nodes.items()
                                   if node not in self.bus.isolated for a in catalog.values()))
            self.assert_safe()

    def assignment(self):
        result={d:self.owners(d) for d in self.nodes[NODES[0]]}
        self.assertTrue(all(len(v)==1 for v in result.values()),result)
        return {d:v[0] for d,v in result.items()}

    def assert_balanced(self):
        assigned=self.assignment()
        loads=[sum(n==node for n in assigned.values()) for node in NODES if node not in self.bus.isolated]
        self.assertLessEqual(max(loads)-min(loads),1,(loads,assigned))
        return assigned

    async def test_two_devices_concurrent_start_and_sticky_owners(self):
        await self.make_cluster(2,reverse=True)
        await self.rounds();self.assertTrue(all(not self.owners(d) for d in self.nodes[NODES[0]]))
        self.now+=17;await self.rounds(4)
        before=self.assert_balanced()
        generations={d:self.nodes[n][d].generation for d,n in before.items()}
        await self.rounds(40)
        self.assertEqual(self.assert_balanced(),before)
        self.assertEqual({d:self.nodes[n][d].generation for d,n in before.items()},generations)

    async def test_five_devices_concurrent_start_pressure_failover_and_return(self):
        await self.make_cluster(5,pressure=(10,20,30),reverse=True)
        self.now+=17;await self.rounds(6)
        before=self.assert_balanced()
        await self.rounds(25);self.assertEqual(self.assignment(),before)
        lost=max(NODES,key=lambda n:sum(owner==n for owner in before.values()))
        self.bus.isolated.add(lost)
        # Its independent permit still has at most 10s to live. Do not fake immediate revocation.
        await self.rounds(12)
        moved=self.assert_balanced()
        self.assertNotIn(lost,moved.values())
        for d,n in before.items():
            if n!=lost:self.assertEqual(moved[d],n)
        self.bus.isolated.clear()
        await self.rounds(30)
        self.assertEqual(self.assignment(),moved)  # Healthy return does not preempt existing owners.

    async def test_five_equal_pressure_balances_without_config_order_bias(self):
        await self.make_cluster(5,reverse=True)
        self.now+=17;await self.rounds(6)
        before=self.assert_balanced()
        await self.rounds(30);self.assertEqual(self.assignment(),before)

    async def test_two_devices_owner_loss_and_remaining_renewals(self):
        await self.make_cluster(2)
        self.now+=17;await self.rounds(5)
        before=self.assert_balanced()
        lost=next(iter(before.values()))
        self.bus.isolated.add(lost)
        await self.rounds(12)
        self.assert_balanced()
        # Admission serialization cannot obstruct already owned device renewal.
        owner=next(a for n,catalog in self.nodes.items() if n not in self.bus.isolated
                   for a in catalog.values() if a.owned())
        generation=owner.generation
        async with owner.placement.lock:
            await asyncio.wait_for(owner.reconcile(),1)
        self.assertTrue(owner.owned());self.assertEqual(owner.generation,generation)

    async def test_local_concurrent_admission_uses_live_owned_slots(self):
        await self.make_cluster(5)
        self.now+=17
        for p in self.placements.values():p.update({'cpu':0,'memory_available_mib':2048})
        local=self.nodes[NODES[0]]
        # Force stale fanouts to prefer node 1 for every device. Only the first may
        # occupy that node: the later locked admissions must re-read its slot cost.
        stale={d:{n:a.status() for n,catalog in self.nodes.items() for key,a in catalog.items() if key==d}
               for d in local}
        for heads in stale.values():
            for n,h in heads.items():h['score']=0 if n==NODES[0] else 1
        originals={d:a.fanout for d,a in local.items()}
        async def fanout(d, action, value=None):
            if action=='status':
                await asyncio.sleep(0)
                return copy.deepcopy(stale[d])
            return await originals[d](action,value)
        for d,a in local.items():a.fanout=lambda action,value=None,d=d:fanout(d,action,value)
        await asyncio.gather(*(a.reconcile() for a in local.values()))
        self.assertEqual(sum(a.owned() for a in local.values()),1)
        self.assert_safe()

    async def test_pressure_formula_slot_expiry_and_conservative_stale_sample(self):
        await self.make_cluster(2)
        p=self.placements[NODES[0]]
        p.cpu=None;p.update({'cpu':80,'memory_available_mib':512})
        self.assertEqual(p.score(),96)
        p.update({'cpu':0,'memory_available_mib':512})
        self.assertEqual(p.score(),76)  # .75*80 + .25*0 + (1024-512)/32
        a=next(iter(p.controllers.values()));a.term=[1,NODES[0]];a.until=self.now+10
        self.assertEqual(p.score(),176)
        self.now+=11;self.assertEqual(p.score(),76)
        self.now+=5;self.assertEqual(p.score(),132)
        for value in [float('nan'),float('inf'),-1,101,True]:
            with self.assertRaises(ValueError):p.update({'cpu':value,'memory_available_mib':2048})

    async def test_lowest_pressure_selected_without_preempting_healthy_owner(self):
        await self.make_cluster(1,pressure=(80,10,50))
        self.now+=17;await self.rounds(4)
        self.assertEqual(self.owners('device_0'),['deskb2x'])
        self.placements['deskb1x'].cpu=0
        self.placements['deskb2x'].cpu=100
        await self.rounds(20)
        self.assertEqual(self.owners('device_0'),['deskb2x'])


class Telemetry(unittest.TestCase):
    def test_camera_pressure_input_uses_bounded_proxy_free_node_metadata(self):
        import datetime,json,time
        p=Placement(config(),{})
        class Response:
            def __enter__(self):return self
            def __exit__(self,*args):pass
            def read(self,limit):
                self.limit=limit
                return json.dumps(dict(id='deskb1x',online=True,cpu=20,
                    observed_at=datetime.datetime.now(datetime.timezone.utc).isoformat())).encode()
        response=Response()
        with patch.object(p.opener,'open',return_value=response) as op, \
                patch('placement.Path.read_text',return_value='MemAvailable: 2097152 kB\n'):
            p.update(p.read_telemetry())
        op.assert_called_once_with('http://10.10.10.11:8010/local',timeout=.8)
        self.assertEqual(response.limit,65536);self.assertEqual(p.score(),20)

    def test_default_all_three_eligible(self):
        import yaml
        value=yaml.safe_load((Path(__file__).resolve().parents[1]/'defaults/main.yml').read_text())
        self.assertEqual(value['desk_smart_devices_eligible_nodes'],list(NODES))
