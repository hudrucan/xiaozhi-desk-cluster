import json
import pathlib
import socket
import sqlite3
import sys
import tempfile
import unittest
from collections import deque
from concurrent.futures import Future
from types import SimpleNamespace
from unittest.mock import Mock, patch

FILES = pathlib.Path(__file__).resolve().parents[1] / 'files'
sys.path.insert(0, str(FILES))
import install_nats_scan
import passive_discovery as passive
from scan_protocol import pack, validate_job, validate_result
from scan_service import Service

MAC = '02:11:22:33:44:55'
OTHER = '02:11:22:33:44:66'
IP = '192.168.1.115'
LOCAL = '192.168.1.101'
NODE = 'deskb1x'


def sight(mac=MAC, ip=IP, name=None, at=100):
    return dict(mac=mac, ip=ip, hostname=name, at=at,
                source='dhcp' if name else 'arp', node=NODE)


class PresenceTests(unittest.TestCase):
    def test_name_only_until_address_and_new_ip_changes_projection(self):
        state = passive.Presence()
        state.observe(sight(ip=None, name='desk-speaker'), 100)
        self.assertEqual(state.projection(), ())
        state.observe(sight(at=101), 101)
        self.assertEqual(state.projection(), ((MAC, IP, 'desk-speaker', ''),))
        state.hit(MAC, IP, 'Vendor', 105)
        before = state.projection()
        state.observe(sight(at=160), 160)
        self.assertEqual(state.projection(), before)
        self.assertEqual(state.targets(639), {})
        self.assertEqual(state.targets(640), {IP: MAC})
        state.observe(sight(ip='192.168.1.116', at=641), 641)
        self.assertEqual(state.projection(), ((MAC, '192.168.1.116', 'desk-speaker', 'Vendor'),))
        state.observe(sight(mac=OTHER, ip='192.168.1.116', at=642), 642)
        self.assertEqual(state.projection(), ((OTHER, '192.168.1.116', '', ''),))

    def test_grace_requires_recent_successful_probe_misses(self):
        state = passive.Presence()
        state.observe(sight(), 100)
        self.assertEqual(state.targets(579), {})
        self.assertEqual(state.targets(580), {IP: MAC})
        state.confirm({IP: MAC}, {}, 580, 581)
        state.confirm({IP: MAC}, {}, 610, 611)
        state.confirm({IP: MAC}, {}, 670, 671)
        self.assertEqual(len(state.projection()), 1)
        state.confirm({IP: MAC}, {}, 700, 701)
        self.assertEqual(state.projection(), ())

        state.observe(sight(at=1000), 1000)
        state.confirm({IP: MAC}, {}, 1480, 1481)
        # A long worker outage never counts as a fresh second miss.
        self.assertEqual(len(state.projection()), 1)
        state.confirm({IP: MAC}, {}, 1800, 1801)
        self.assertEqual(len(state.projection()), 1)
        state.confirm({IP: MAC}, {}, 1830, 1831)
        self.assertEqual(state.projection(), ())

    def test_confirmed_target_or_passive_hit_resets_age_and_racing_miss(self):
        state = passive.Presence()
        state.observe(sight(), 100)
        state.confirm({IP: MAC}, {IP: MAC}, 580, 581)
        self.assertEqual(state.targets(1060), {})
        state.confirm({IP: MAC}, {}, 1061, 1062)
        state.observe(sight(at=1091), 1091)
        state.confirm({IP: MAC}, {}, 1090, 1092)
        self.assertEqual(state.misses, {})
        self.assertEqual(state.targets(1570), {})
        # A repeated old observation cannot clear newer misses.
        state.confirm({IP: MAC}, {}, 1571, 1572)
        state.observe(sight(at=1091), 1572)
        self.assertIn(MAC, state.misses)

    def test_invalid_sightings_and_cache_bounds(self):
        for bad in (sight(ip='0.0.0.0'), sight(ip='169.254.0.1'), sight(ip=LOCAL),
                    sight(ip='192.168.1.186'), sight(mac='ff:ff:ff:ff:ff:ff'),
                    sight(name='bad|field'), sight(at=104), sight(at=float('nan')),
                    sight(ip=None), dict(sight(), node='outsider'), None):
            self.assertFalse(passive.valid_sighting(bad, NODE, 100), bad)
        cache = passive.Sightings()
        cache.add(sight(ip=None, name='desk-speaker'))
        cache.add(sight(at=102))
        page = cache.page('', 9999, 102)
        self.assertEqual(len(page['sightings']), 2)
        self.assertEqual(cache.page(page['epoch'], page['cursor'], 102)['sightings'], [])
        self.assertEqual(cache.page('', 0, 703)['sightings'], [])
        for number in range(513):
            cache.add(sight(mac=f'02:11:22:33:{number // 256:02x}:{number % 256:02x}'))
        self.assertEqual(len(cache.entries), 512)
        self.assertEqual(len(cache.page('', 0, 102)['sightings']), 128)


class ProbeTests(unittest.TestCase):
    def probe(self, gateway=True):
        local = bytes.fromhex('021122334499')
        first = bytes.fromhex(MAC.replace(':', ''))
        control = bytes.fromhex('021122334488')
        gateway_ip = passive.GATEWAY
        second = '192.168.1.116'
        recv = deque()
        sent = []
        expected = {IP: MAC, second: OTHER}
        arp = Mock()
        arp.__enter__ = Mock(return_value=arp)
        arp.__exit__ = Mock()

        def reply(ip, mac, target=LOCAL):
            return (local + mac + b'\x08\x06\x00\x01\x08\x00\x06\x04\x00\x02' + mac
                    + socket.inet_aton(ip) + local + socket.inet_aton(target))

        def send(frame):
            dst, ip = frame[:6], socket.inet_ntoa(frame[38:42])
            sent.append((dst, ip))
            if ip == IP:
                recv.extend((reply(IP, control), reply(IP, first, second), reply(IP, first)))
            elif ip == gateway_ip and gateway:
                recv.append(reply(gateway_ip, control))
            return len(frame)

        arp.send.side_effect = send
        arp.recv.side_effect = lambda _: recv.popleft()
        with (patch('mdns.interface_address', return_value=LOCAL),
              patch.object(pathlib.Path, 'read_text', return_value=local.hex(':')),
              patch.object(passive.socket, 'socket', return_value=arp),
              patch.object(passive.select, 'select', side_effect=lambda *a: ([arp] if recv else [], [], []))):
            if not gateway:
                with self.assertRaisesRegex(OSError, 'inconclusive'):
                    passive.probe(expected)
                return
            found, stats = passive.probe(expected)
        self.assertEqual(found, {IP: MAC})
        self.assertEqual(stats, {'received': 1})
        self.assertEqual(sent, [(b'\xff' * 6, gateway_ip), (first, IP),
                                (bytes.fromhex(OTHER.replace(':', '')), second), (b'\xff' * 6, second)])

    def test_targeted_frames_are_bounded_and_verify_mac_ip_pair(self):
        self.probe()
        self.probe(gateway=False)

    def test_scoped_acl_and_signed_probe_result(self):
        secret = {'coordinators': {NODE: {'user': 'coordinator', 'password': 'test'}},
                  'workers': {NODE: {'user': 'worker', 'password': 'test'}}}
        coordinator, worker = install_nats_scan.users(secret, passive=True)
        self.assertIn('desk.network.sighting.*', coordinator['permissions']['subscribe']['allow'])
        self.assertEqual(worker['permissions']['publish']['allow'], ['desk.network.sighting.' + NODE])
        self.assertNotIn('publish', install_nats_scan.users(secret)[1]['permissions'])
        job = dict(id='a' * 32, owner=NODE, term=[7, NODE], worker=NODE,
                   plugin='probe', deadline=108, targets={IP: MAC})
        self.assertEqual(validate_job(job, NODE, now=100), job)
        result = dict(id=job['id'], term=job['term'], worker=NODE,
                      state='ready', found={IP: MAC}, stats={'received': 1})
        with patch('scan_protocol.time.time', return_value=102):
            self.assertEqual(validate_result(result, job)[0], {IP: MAC})
            with self.assertRaises(ValueError):
                validate_result(dict(result, found={IP: OTHER}), job)


class PromotionTests(unittest.TestCase):
    def test_only_changed_projection_promotes_and_other_native_scan_gets_full_set(self):
        permitted = Mock(return_value=True)
        engine = passive.Discovery(permitted)
        native = Mock()
        native_state = Mock(return_value=SimpleNamespace(processScan=False))
        plugins = [{'unique_prefix': 'ARPSCAN', 'database_column_definitions': []}]
        engine.applied = ()
        engine.presence.observe(sight(name='desk-speaker'), 100)
        with tempfile.TemporaryDirectory() as td:
            log = pathlib.Path(td) / 'result'
            engine.promote(None, plugins, native, native_state, log)
            native.process_plugin_events.assert_called_once()
            args = native.process_plugin_events.call_args.args
            self.assertEqual(args[1]['database_column_definitions'][0]['mapped_to_column'], 'scanName')
            self.assertEqual(args[2][0][15], 'desk-speaker')
            self.assertIn(MAC, log.read_text())
            ino = log.stat().st_ino
            engine.presence.observe(sight(at=160), 160)
            engine.promote(None, plugins, native, native_state, log)
            native.process_plugin_events.assert_called_once()
            self.assertEqual(log.stat().st_ino, ino)

            native_state.return_value.processScan = True
            engine.promote(None, plugins, native, native_state, log)
            self.assertEqual(native.process_plugin_events.call_count, 2)
            self.assertEqual(native.process_plugin_events.call_args.args[2][0][2:4], (MAC, IP))
            self.assertEqual(log.stat().st_ino, ino)
            native_state.return_value.processScan = False
            engine.presence.forget(MAC)
            permitted.return_value = False
            engine.promote(None, plugins, native, native_state, log)
            self.assertEqual(native.process_plugin_events.call_count, 2)
            permitted.return_value = True
            engine.promote(None, plugins, native, native_state, log)
            native_state.assert_called_with('Process scan: True', None, None, None, None, True)

    def test_seed_then_full_unchanged_or_failed_does_not_clear_live_rows(self):
        engine = passive.Discovery(lambda: True)
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE Devices(devMac,devLastIP,devVendor,devName,devPresentLastScan)')
        db.execute('INSERT INTO Devices VALUES(?,?,?,?,1)', (MAC, IP, 'Vendor', 'speaker'))
        db.execute('INSERT INTO Devices VALUES(?,?,?,?,1)', (OTHER, passive.GATEWAY, '', 'gateway'))
        page = dict(state='ready', epoch='fresh', cursor=0, sightings=[])
        with (patch.object(passive, 'local_request', return_value=page),
              patch.object(passive.time, 'time', return_value=1000),
              patch.object(passive, 'changes', return_value={'new_devices': 0, 'ip_changes': 0}),
              patch.object(passive, 'save_json') as save):
            self.assertFalse(engine.advance(SimpleNamespace(sql=db)))
            self.assertEqual(engine.presence.targets(1000), {IP: MAC, passive.GATEWAY: OTHER})
            result = Future()
            result.set_result({'found': {IP: [MAC, 'Vendor'], passive.GATEWAY: [OTHER, '']},
                               'stats': {'received': 2}})
            engine.job = ('arp', {}, 993, result)
            engine.full_started = 993
            self.assertFalse(engine.advance(SimpleNamespace(sql=db)))
            self.assertTrue(save.call_args.args[1]['unchanged'])
            self.assertEqual(save.call_args.args[1]['new_devices'], 0)
            self.assertEqual(engine.presence.targets(1000), {})
            result = Future()
            result.set_exception(OSError('no eligible worker'))
            engine.job = ('probe', {IP: MAC}, 996, result)
            self.assertFalse(engine.advance(SimpleNamespace(sql=db)))
            self.assertEqual(engine.presence.misses, {})

    def test_import_disabled_and_lease_lost_do_not_promote(self):
        for permitted, enabled in ((True, False), (False, True)):
            engine = passive.Discovery(lambda: permitted, lambda: enabled)
            engine.presence.observe(sight(), 100)
            native = Mock()
            engine.promote(None, [], native, Mock(), pathlib.Path('/unused'))
            native.process_plugin_events.assert_not_called()


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_cache_accepts_only_signed_matching_node_sightings(self):
        service = Service(dict(node=NODE, key='test-key', passive=True))
        value = sight(at=passive.time.time())
        for subject, key in (('deskb2x', 'test-key'), (NODE, 'wrong-key'), (NODE, 'test-key')):
            msg = SimpleNamespace(subject='desk.network.sighting.' + subject, data=pack(value, key))
            await service.seen_sighting(msg)
            self.assertEqual(len(service.sightings.entries), int(subject == NODE and key == 'test-key'))


if __name__ == '__main__':
    unittest.main()
