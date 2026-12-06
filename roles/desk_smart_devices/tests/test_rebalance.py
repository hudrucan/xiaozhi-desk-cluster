"""Real voters and signed fake NATS; deterministic BOOTTIME, no device IO."""
import asyncio
import unittest
from unittest.mock import patch
import test_balance as fixtures
from test_service import NODES,config
from rebalance import settings
from service import Metadata,validate
import json


class Rebalancing(unittest.IsolatedAsyncioTestCase):
    make_cluster=fixtures.Balance.make_cluster
    close_transports=fixtures.Balance.close_transports
    owners=fixtures.Balance.owners
    assert_safe=fixtures.Balance.assert_safe
    assignment=fixtures.Balance.assignment

    async def seed(self, loads=(3,3,0)):
        await self.make_cluster(sum(loads))
        patcher=patch('transport.clock',lambda:self.now);patcher.start();self.addCleanup(patcher.stop)
        self.now+=17
        devices=iter(sorted(self.nodes[NODES[0]]))
        for node,count in zip(NODES,loads):
            for _ in range(count):
                a=self.nodes[node][next(devices)]
                term=[1,node]
                votes=await a.fanout('lease',dict(term=term,definition=a.definition))
                self.assertEqual(a.valid_votes(votes,term),3)
                a.term,a.generation,a.until=term,'a'*32,self.now+10
        self.events=[]
        await self.tick(0)

    def loads(self):
        return [sum(a.owned() for a in self.nodes[n].values()) for n in NODES]

    async def tick(self, delta=2, steps=True):
        self.now+=delta
        for p in self.placements.values():p.update(dict(cpu=0,memory_available_mib=2048))
        for n,catalog in self.nodes.items():
            if n not in self.bus.isolated:
                for a in catalog.values():
                    await a.reconcile();self.assert_safe()
        before={d:self.owners(d) for d in self.nodes[NODES[0]]}
        if steps:
            await asyncio.gather(*(p.rebalance.step() for n,p in self.placements.items() if n not in self.bus.isolated))
        after={d:self.owners(d) for d in before}
        changes=[d for d in before if before[d] and not after[d]]
        self.assertLessEqual(len(changes),1)
        for d in changes:self.events.append((self.now,d,before[d][0]))
        self.assert_safe()

    async def advance(self, seconds):
        for _ in range(seconds//2):await self.tick()

    async def test_ownerless_node_skips_local_fleet_fanout(self):
        from unittest.mock import AsyncMock
        from types import SimpleNamespace
        from rebalance import Rebalance
        fanout=AsyncMock()
        controller=SimpleNamespace(owned=lambda:False,fanout=fanout)
        policy=Rebalance({'node':NODES[0],'members':dict.fromkeys(NODES)}, {'uv':controller})
        policy.hold_since=10
        await policy.step()
        fanout.assert_not_awaited()
        self.assertIsNone(policy.hold_since)

    async def test_330_two_single_releases_then_stable_and_no_ping_pong(self):
        await self.seed()
        before=self.assignment()
        await self.advance(58);self.assertEqual(self.loads(),[3,3,0]);self.assertFalse(self.events)
        await self.tick();self.assertEqual(len(self.events),1)
        at,device,source=self.events[0]
        self.assertEqual(source,NODES[0]);self.assertEqual(device,'device_2')
        for catalog in self.nodes.values():
            self.assertIsNone(catalog[device].lease.status()['holder'])
            with self.assertRaises(ValueError):catalog[device].rpc('lease',dict(term=[1,source],definition=catalog[device].definition),source)
        self.assertGreater(self.nodes[source][device].claim_until,self.now)
        await self.tick();self.assertEqual(sorted(self.loads()),[1,2,3])
        self.assertNotEqual(self.owners(device),[source])
        await self.advance(122)
        self.assertEqual(self.loads(),[2,2,2]);self.assertEqual(len(self.events),2)
        self.assertGreaterEqual(self.events[1][0]-at,60)
        self.assertLessEqual(self.events[1][0]-at,66)
        final=self.assignment();generations={d:self.nodes[n][d].generation for d,n in final.items()}
        await self.advance(240)
        self.assertEqual(self.assignment(),final);self.assertEqual(len(self.events),2)
        self.assertEqual({d:self.nodes[n][d].generation for d,n in final.items()},generations)
        m=Metadata();m.update(self.nodes[NODES[0]])
        self.assertIn('last_release_at',json.loads(m.payload)['rebalance'])

    async def test_one_slot_difference_never_releases(self):
        for loads in [(2,2,1),(3,2,2)]:
            await self.seed(loads);await self.advance(190)
            self.assertEqual(self.loads(),list(loads));self.assertFalse(self.events)

    async def test_reset_hold_disabled_stale_and_drain(self):
        await self.seed();await self.advance(40)
        policy=self.placements[NODES[0]].rebalance
        self.assertIsNotNone(policy.hold_since)
        # A known local drain suppresses the entire automatic handoff policy.
        c=self.nodes[NODES[2]]['device_0'];(c.root/'drain').touch()
        await policy.step();self.assertIsNone(policy.hold_since)
        (c.root/'drain').unlink()
        await self.tick();await self.advance(40);self.assertFalse(self.events)
        # Missing authoritative peer response must reset even a matured timer.
        self.bus.isolated.add(NODES[2])
        await policy.step()
        self.assertIsNone(policy.hold_since);self.assertFalse(self.events)
        self.bus.isolated.clear()
        policy.enabled=False
        await self.advance(100);self.assertFalse(self.events)

    async def test_ownerless_dual_owner_quarantine_busy_and_bad_term_fail_closed(self):
        await self.seed();policy=self.placements[NODES[0]].rebalance
        a=self.nodes[NODES[0]]['device_2']
        a.worker.lock.acquire()
        try:
            await self.advance(64);self.assertFalse(self.events);self.assertTrue(a.owned())
        finally:a.worker.lock.release()
        other=self.nodes[NODES[2]]['device_0']
        other.term=[1,NODES[2]];other.until=self.now+10
        await policy.step();self.assertIsNone(policy.hold_since)
        other.term=None;other.until=0
        old=a.until;a.until=0
        await policy.step();self.assertIsNone(policy.hold_since)
        a.until=old
        other.lease.quarantine=self.now+17
        await policy.step();self.assertIsNone(policy.hold_since)
        other.lease.quarantine=self.now
        with self.assertRaises(ValueError):
            a.rpc('release',dict(term=[1,NODES[1]],definition=a.definition),NODES[1])
        self.assertTrue(a.owned())

    async def test_lost_release_ack_never_restores_owner_and_old_renewal_rejected(self):
        await self.seed();a=self.nodes[NODES[0]]['device_2']
        real=a.fanout
        async def lose(action,value=None):
            result=await real(action,value)
            if action=='release':result.pop(NODES[2])
            return result
        with patch.object(a,'fanout',side_effect=lose):
            self.assertFalse(await a.release_for_rebalance())
        self.assertFalse(a.owned());self.assertIsNone(a.term)
        self.assertFalse(a.worker.lock.locked())
        await self.tick();self.assertNotEqual(self.owners(a.device),[NODES[0]])
        self.assertTrue(all(p.rebalance.cooldown_until>self.now for p in self.placements.values()))

    async def test_hold_resets_on_balanced_view_and_stale_collection(self):
        await self.seed();await self.advance(40)
        policy=self.placements[NODES[0]].rebalance
        self.assertIsNotNone(policy.hold_since)
        first=self.nodes[NODES[0]]['device_0'];real=first.fanout
        async def balanced(action,value=None):
            result=await real(action,value)
            for node,reply in result.items():
                for i,(device,head) in enumerate(sorted(reply['devices'].items())):
                    head['owned']=node==NODES[i%3]
            return result
        with patch.object(first,'fanout',side_effect=balanced):await policy.step()
        self.assertIsNone(policy.hold_since);self.assertFalse(self.events)
        await policy.step();self.assertIsNotNone(policy.hold_since)
        async def delayed(action,value=None):
            result=await real(action,value);self.now+=5;return result
        with patch.object(first,'fanout',side_effect=delayed):await policy.step()
        self.assertIsNone(policy.hold_since);self.assertFalse(self.events)

    def test_configuration_defaults_and_rejects_bad_bounds(self):
        self.assertEqual(settings({}),(True,60,60))
        for change in [dict(rebalance_enabled=1),dict(rebalance_hold_seconds=0),
                       dict(rebalance_cooldown_seconds=59),dict(rebalance_hold_seconds=float('nan'))]:
            with self.assertRaises(ValueError):validate(dict(config(),**change))
        self.assertEqual(settings(dict(rebalance_enabled=False,rebalance_hold_seconds=10,rebalance_cooldown_seconds=90)),(False,10,90))
