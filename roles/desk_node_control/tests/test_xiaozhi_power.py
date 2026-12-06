"""Exercise three durable voters and the fixed service boundary without systemd."""
from contextlib import contextmanager
from email.message import Message
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

ROLES = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROLES / role / 'files') for role in ('desk_node_control', 'desk_monitoring')]
from node_control import Control, Failure
from xiaozhi_power import PEER, Power, SEED, UNITS, same_origin


class PowerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.members = [dict(id=f'deskb{i}x', private=f'10.10.10.{i+10}',
                             management=f'192.168.1.{i+100}') for i in (1, 2, 3)]
        self.controls, self.active, self.commands, self.blocked = {}, {}, [], set()
        self.dead = set()
        self.transitions = {}
        for member in self.members:
            name = member['id']
            self.active[name] = True
            self.controls[name] = self.make(name)

    def make(self, node):
        path = self.root / node
        path.mkdir(exist_ok=True)
        runtime = path / 'run'
        runtime.mkdir(exist_ok=True)
        c = Control(dict(node=node, members=self.members, key='aa'*32, public_host='192.168.1.186'),
                    path / 'state.json')
        def run(args, **options):
            self.assertEqual(tuple(args[-4:]), ('xiaozhi-worker', 'xiaozhi-core',
                                               'xiaozhi-mqtt-gateway', 'xiaozhi-runtime-apply'))
            verb = args[1]
            self.commands.append((node, tuple(args[1:-4])))
            if verb == 'is-active':
                active = self.active[node]
                settled = 'active' if active else 'inactive'
                states = [self.transitions.get(node, settled), settled, settled, settled]
                return SimpleNamespace(stdout='\n'.join(states),
                                       returncode=0 if active else 3)
            if (node, verb) in self.blocked:
                raise subprocess.TimeoutExpired(verb, 1)
            if verb in ('stop', 'start'):
                self.active[node] = verb == 'start'
        def peer(target, route, body):
            if target in self.dead:
                raise Failure(503, 'Fixture unavailable')
            return self.controls[target].power.peer(route.removeprefix(PEER), body)
        c.peer = peer
        c.power = Power(c, runtime=runtime, run=run)
        c.power.runtime_idle = Mock(return_value=True)
        c.power.notify = Mock()
        return c

    def off(self, power):
        return power.set(dict(xiaozhi_power='off', token=power.prepare()['token'], confirm='OFF'))

    def test_status_reads_all_three_heads_and_units_concurrently(self):
        power = self.controls['deskb1x'].power
        peer = power.control.peer
        # All six calls must reach the barrier before any can return.
        barrier = threading.Barrier(6, timeout=2)

        def parallel(target, route, body):
            barrier.wait()
            return peer(target, route, body)

        with patch.object(power.control, 'peer', side_effect=parallel) as calls:
            self.assertEqual(power.status()['revision'], 0)
            self.assertEqual({call.args[:2] for call in calls.call_args_list},
                             {(member['id'], PEER + action) for member in self.members
                              for action in ('head', 'units')})

    def test_status_cache_expires_after_two_seconds(self):
        power = self.controls['deskb1x'].power
        with patch('xiaozhi_power.time.monotonic', return_value=100) as clock, \
             patch.object(power, 'fanout', wraps=power.fanout) as fanout:
            before = power.status()
            clock.return_value = 101.99
            self.assertEqual(power.status(), before)
            self.assertEqual(fanout.call_count, 2)
            clock.return_value = 102
            self.assertEqual(power.status(), before)
            self.assertEqual(fanout.call_count, 4)

    def test_set_and_apply_invalidate_a_live_status_cache(self):
        power = self.controls['deskb1x'].power
        with patch('xiaozhi_power.time.monotonic', return_value=100):
            self.assertEqual(power.status()['xiaozhi_power'], 'on')
            real_readback = power.wait_readback

            def readback(head, readings):
                self.assertEqual(power.status()['xiaozhi_power'], 'off')
                return real_readback(head, readings)

            with patch.object(power, 'wait_readback', side_effect=readback):
                self.assertEqual(self.off(power)['result'], 'done')
            with patch.object(power, 'fanout', wraps=power.fanout) as fanout:
                self.assertEqual(power.status()['state'], 'off')
                self.assertEqual(fanout.call_count, 2)
                power.apply(power.journal.status(True))
                self.assertEqual(power.status()['state'], 'off')
                self.assertEqual(fanout.call_count, 4)

    @contextmanager
    def readback_clock(self, tick=None):
        elapsed = []

        def sleep(seconds):
            elapsed.append(seconds)
            if tick:
                tick(sum(elapsed))

        with patch('xiaozhi_power.time.monotonic', side_effect=lambda: sum(elapsed)), \
             patch('xiaozhi_power.time.sleep', side_effect=sleep):
            yield elapsed

    def test_notification_posts_once_to_applied_vip_even_when_redirected(self):
        power = self.controls['deskb1x'].power
        power.control.config['power_ntfy_token'] = 'x' * 32
        result = {'xiaozhi_power': 'on', 'result': 'done'}
        with patch('xiaozhi_power.HTTPConnection') as connect, patch('builtins.print') as log:
            conn = connect.return_value
            response = MagicMock(status=302)
            response.__enter__.return_value = response
            conn.getresponse.return_value = response
            Power.notify(power, result)
            connect.assert_called_once_with('192.168.1.186', 2586, timeout=2)
            conn.request.assert_called_once_with('POST', '/desk-events', 'Xiaozhi on · done'.encode(), {
                'Authorization': 'Bearer ' + 'x' * 32,
                'Title': 'Xiaozhi power',
                'Content-Type': 'text/plain; charset=utf-8',
            })
            conn.close.assert_called_once()
            log.assert_called_once_with('Xiaozhi power notification was not delivered', flush=True)

    def test_expired_challenge_and_fixed_fields(self):
        power = self.controls['deskb1x'].power
        token = power.prepare()
        with patch('xiaozhi_power.time.time', return_value=token['expires']):
            with self.assertRaises(Failure):
                power.set(dict(xiaozhi_power='off', token=token['token'], confirm='OFF'))
        for unit in ('xiaozhi-control-plane', 'nats-server', 'keepalived', 'random.service'):
            with self.assertRaises(Failure):
                power.set(dict(SEED, unit=unit))
            with self.assertRaises(Failure):
                power.peer('apply', dict(revision=1, unit=unit))
        self.assertEqual(self.commands, [])

    def test_all_node_readback_and_reboot_remask_then_explicit_on(self):
        power = self.controls['deskb1x'].power
        self.assertEqual(self.off(power)['result'], 'done')
        for node, c in self.controls.items():
            self.assertTrue(c.power.paused.is_file())
            self.assertFalse(c.power.admission.exists())
            mutations = [args for source,args in self.commands if source == node and args[0] != 'is-active']
            self.assertEqual(mutations, [('stop',), ('mask', '--runtime')])
        self.assertEqual(power.notify.call_count, 1)
        self.assertEqual(self.off(power)['result'], 'done')
        self.assertEqual(power.notify.call_count, 1)
        self.commands.clear()
        old = self.controls['deskb2x'].power
        old.paused.unlink()
        self.controls['deskb2x'] = self.make('deskb2x')
        rebooted = self.controls['deskb2x'].power
        rebooted.reconcile()
        self.assertTrue(rebooted.paused.is_file())
        self.assertIn(('deskb2x', ('mask', '--runtime')), self.commands)
        self.assertEqual(rebooted.status()['state'], 'off')
        self.assertEqual(power.set(SEED)['result'], 'done')
        self.assertEqual(power.notify.call_count, 2)
        for node,c in self.controls.items():
            self.assertTrue(c.power.admission.is_file())
            self.assertFalse(c.power.paused.exists())
            self.assertIn((node, ('unmask','--runtime')), self.commands)
            self.assertIn((node, ('start',)), self.commands)

    def test_partial_readback_and_missing_majority(self):
        power = self.controls['deskb1x'].power
        self.blocked.add(('deskb3x', 'stop'))
        with self.readback_clock() as elapsed:
            result = self.off(power)
        self.assertEqual(sum(elapsed), 15)
        self.assertEqual(result['result'], 'partial')
        self.assertEqual(result['nodes']['deskb3x']['units'], dict.fromkeys(UNITS,'active'))
        self.assertFalse(self.controls['deskb3x'].power.paused.exists())
        self.dead.update(('deskb2x','deskb3x'))
        self.assertEqual(power.set(SEED)['result'], 'failed')
        self.assertEqual(power.journal.status(True)['value'], {'xiaozhi_power':'off'})

    def test_transitional_worker_is_confirmed_only_after_settling(self):
        power = self.controls['deskb1x'].power
        slow = self.controls['deskb3x'].power
        original_run = slow.run

        def run(args, **options):
            result = original_run(args, **options)
            if args[1] == 'stop':
                self.transitions[slow.node] = 'deactivating'
            elif args[1] == 'start':
                self.transitions[slow.node] = 'activating'
            return result

        slow.run = run
        for desired, transitional, command in (
                ('off', 'deactivating', 'stop'), ('on', 'activating', 'start')):
            with self.subTest(desired=desired):
                self.commands.clear()
                power.notify.reset_mock()

                def tick(seconds):
                    power.notify.assert_not_called()
                    self.assertEqual(self.transitions[slow.node], transitional)
                    self.assertFalse(slow.paused.exists())
                    if seconds == 1:
                        self.assertEqual(slow.reconcile(), 1)
                    elif seconds == 2:
                        del self.transitions[slow.node]
                        slow.reconcile()

                with self.readback_clock(tick) as elapsed:
                    result = self.off(power) if desired == 'off' else power.set(SEED)
                self.assertEqual(elapsed, [1, 1])
                self.assertEqual(result['result'], 'done')
                self.assertTrue(result['nodes'][slow.node]['matches'])
                self.assertEqual(slow.paused.exists(), desired == 'off')
                self.assertEqual(self.commands.count((slow.node, (command,))), 1)
                power.notify.assert_called_once_with(result)

    def test_stuck_transition_returns_partial_and_notifies_at_deadline(self):
        power = self.controls['deskb1x'].power
        slow = self.controls['deskb3x'].power
        self.active[slow.node] = False
        self.transitions[slow.node] = 'deactivating'
        with self.readback_clock(lambda _: power.notify.assert_not_called()) as elapsed:
            result = self.off(power)
        self.assertEqual(elapsed, [1] * 15)
        self.assertEqual(result['result'], 'partial')
        self.assertEqual(result['nodes'][slow.node]['units']['xiaozhi-worker'], 'deactivating')
        self.assertFalse(slow.paused.exists())
        power.notify.assert_called_once_with(result)

    def test_pending_settings_refuses_change_and_stale_on_cannot_boot_alone(self):
        power = self.controls['deskb1x'].power
        self.controls['deskb3x'].power.runtime_idle.return_value = False
        with self.assertRaises(Failure):
            self.off(power)
        self.dead.update(('deskb2x','deskb3x'))
        power.reconcile()
        self.assertFalse(power.admission.exists())
        self.assertEqual(self.commands, [])

    def test_quorum_recovers_off_accepted_before_coordinator_failure(self):
        power = self.controls['deskb1x'].power
        off = {'xiaozhi_power': 'off'}
        ballot = [1, 'deskb3x']
        for member in ('deskb2x', 'deskb3x'):
            self.controls[member].power.journal.accept(1, ballot, off)
        power.reconcile()
        for c in self.controls.values():
            c.power.reconcile()
        self.assertEqual(power.status()['state'], 'off')
        self.assertEqual(power.status()['revision'], 1)

    def test_power_change_respects_existing_maintenance_lease(self):
        power = self.controls['deskb1x'].power
        self.controls['deskb3x'].state['maintenance'] = {'state': 'maintenance'}
        with self.assertRaisesRegex(Failure, 'Finish node maintenance'):
            self.off(power)
        self.assertEqual(power.journal.status()['revision'], 0)
        self.assertEqual(self.commands, [])

    def test_origin_checks_forwarded_https_and_fetch_site(self):
        headers = Message()
        headers['Host'] = '192.168.1.186'
        headers['Origin'] = 'http://192.168.1.186'
        self.assertTrue(same_origin(headers,'192.168.1.186'))
        headers['Sec-Fetch-Site'] = 'same-site'
        self.assertFalse(same_origin(headers,'192.168.1.186'))
        headers.replace_header('Sec-Fetch-Site','same-origin')
        headers.replace_header('Host','cluster.huynm.dev')
        headers.replace_header('Origin','https://cluster.huynm.dev')
        self.assertFalse(same_origin(headers,'192.168.1.186'))
        headers['X-Forwarded-Proto'] = 'https'
        self.assertTrue(same_origin(headers,'192.168.1.186'))
        headers['Origin'] = 'https://evil.example'
        self.assertFalse(same_origin(headers,'192.168.1.186'))
