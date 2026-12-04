"""Aquarium document validation, quorum replication and Unix socket contract."""
import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest

from test_service import Bus, NODES, SharedRPC, config
from aquarium_log import AquariumLog, ZONE, feeds, water_test
from aquarium_submit import AquariumSubmit
from config_journal import Failure


class Validation(unittest.TestCase):
    def test_feed_validation(self):
        valid = dict(time='23:59', portions=1, enabled=False, note='a' * 80)
        self.assertEqual(feeds([valid])[0]['time'], '23:59')
        for patch in (dict(time='9:00'), dict(time='24:00'), dict(time='09:60'),
                      dict(portions=0), dict(portions=True), dict(portions=10),
                      dict(enabled=1), dict(note='a' * 81), dict(id='')):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                feeds([{**valid, **patch}])
        for inputs in ([valid, valid], [dict(valid, time=f'{hour:02}:00') for hour in range(13)]):
            with self.assertRaises(ValueError):
                feeds(inputs)

    def test_water_validation(self):
        valid = dict(date='2024-02-29', temp=40, ph=4, nh3=0, no2=None, note='水' * 200)
        self.assertIsNone(water_test(valid)['tds'])
        self.assertEqual(water_test(valid)['nh3'], 0)
        for patch in (dict(date='2023-02-29'), dict(date='2024-2-29'), dict(date=None),
                      dict(temp=9), dict(ph=10.01), dict(po4=-1), dict(gh=True),
                      dict(tds=float('inf')), dict(note='水' * 201)):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                water_test({**valid, **patch})


class JournalCluster(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bus = Bus()
        self.logs = {}
        for node in NODES:
            root = self.root / node
            root.mkdir()
            cfg = config(node)
            transport = SharedRPC(cfg, {}, self.bus.connect)
            self.logs[node] = transport.aquarium = AquariumLog(root, cfg, transport)
            await transport.start()
            self.addAsyncCleanup(transport.close)

    async def test_socket_commands_and_catchup(self):
        first, second, third = (self.logs[node] for node in NODES)
        socket = self.root / 'aquarium.sock'
        submit = AquariumSubmit(config(NODES[0]), {}, self.bus.connect, first)
        server = await asyncio.start_unix_server(submit.handle, socket)
        self.addAsyncCleanup(self.close_server, server)

        async def request(command, **data):
            reader, writer = await asyncio.open_unix_connection(socket)
            try:
                writer.write(json.dumps(dict(command=command, **data)).encode() + b'\n')
                await writer.drain()
                return json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()

        self.assertEqual((await request('feeder get'))['data']['feeds'], [])
        self.bus.isolated.add(NODES[2])
        feed = dict(time='07:00', portions=2, enabled=True, note='fixture')
        saved = await request('feeder put', feeds=[feed])
        self.assertEqual(saved['replicas'], 2)
        self.assertEqual((await second.handle(dict(command='feeder get')))['data'], saved['data'])
        self.bus.isolated.clear()
        self.assertEqual((await third.handle(dict(command='feeder get')))['data'], saved['data'])

        today = datetime.now(ZONE).date()
        earlier = (today - timedelta(days=4)).isoformat()
        valid = dict(date=earlier, temp=25)
        result = await request('water add', test=valid)
        self.assertEqual(result['replicas'], 3)
        ident = result['data']['id']
        self.assertEqual((await request('water list', days=1))['data'], [])
        self.assertEqual((await request('water list', days=7))['data'][0]['id'], ident)
        updated = await request('water update', id=ident, test=dict(date=today.isoformat(), ph=7.5))
        restarted = AquariumLog(self.root / NODES[1], config(NODES[1]), second.transport)
        self.assertEqual((await restarted.handle(dict(command='water list', days=1)))['data'], [updated['data']])
        self.assertEqual((await request('water delete', id=ident))['replicas'], 3)
        self.assertEqual((await request('water list', days=365))['data'], [])
        self.assertEqual((await request('water delete', id=ident))['status'], 404)
        self.assertEqual((await request('water add', test=dict(date='bad')))['status'], 400)

        self.bus.isolated.update(NODES[1:])
        self.assertEqual((await request('feeder put', feeds=[]))['status'], 503)
        self.assertEqual((await request('feeder get'))['data'], saved['data'])
        self.assertNotIn(b'fixture', (self.root / NODES[0] / 'aquarium-feeder.bin').read_bytes())

    @staticmethod
    async def close_server(server):
        server.close()
        await server.wait_closed()

    async def test_interrupted_proposal_is_recovered_before_the_next_write(self):
        first, second = (self.logs[node] for node in NODES[:2])
        document = 'aquarium/feeder'
        ballot = [1, NODES[0]]
        value = dict(feeds=feeds([dict(time='06:30', portions=1, enabled=True)]), updated_at=None)
        for log in (first, second):
            log.rpc(document, 'promise', dict(revision=1, ballot=ballot), NODES[0])
            log.rpc(document, 'accept', dict(revision=1, ballot=ballot, value=value), NODES[0])
        self.assertEqual(first.rpc(document, 'revision', None, NODES[0])['revision'], 0)
        await second.handle(dict(command='feeder put', feeds=[]))
        self.assertEqual(first.rpc(document, 'revision', None, NODES[0])['revision'], 2)
        self.assertEqual((await first.handle(dict(command='feeder get')))['data']['feeds'], [])
        with self.assertRaises(Failure):
            first.rpc(document, 'commit', dict(revision=3, value=value, certificate=[]), NODES[0])
