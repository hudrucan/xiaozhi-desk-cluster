"""Offline recovery votes using three temporary Node Control state files."""
import importlib.util
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch


SOURCE = Path(__file__).resolve().parents[2] / 'desk_node_control/files/node_control.py'
SPEC = importlib.util.spec_from_file_location('node_control', SOURCE)
nc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nc)

MEMBERS = [
    {'id': f'deskb{i}x', 'private': f'10.10.10.{i}', 'management': f'192.0.2.{i}'}
    for i in (1, 2, 3)
]
FIRST, SECOND, THIRD = [member['id'] for member in MEMBERS]
BOOT = '12345678-1234-1234-1234-123456789abc'
NEW_BOOT = '22345678-1234-1234-1234-123456789abc'
ATTEMPT = '32345678-1234-1234-1234-123456789abc'
OWNER = {'node': FIRST, 'boot': BOOT, 'attempt': ATTEMPT}


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.controls = {}
        self.status = {FIRST: ('down', 900), SECOND: ('up', 900), THIRD: ('down', 900)}
        self.unavailable = set()
        self.events = []
        self.context = threading.local()
        for member in MEMBERS:
            node = member['id']
            config = {'node': node, 'members': MEMBERS, 'key': 'ab' * 32, 'wifi_recovery_enabled': True}
            control = nc.Control(config, self.root / node / 'state.json', reboot=Mock())
            control.notify_wifi_recovery = Mock()
            self.controls[node] = control

    def request(self, node, action, payload):
        self.events.append((node, action))
        if node in self.unavailable:
            raise nc.Failure(503, 'Fixture peer unavailable')
        return self.controls[node].wifi_action(action, payload, MEMBERS[0]['private'])

    def coordinate(self, action='reserve', boot=BOOT, current=BOOT, reason='driver_crash'):
        # Each request gets that node's local sample under the concurrent coordinator.
        def call(node, operation, payload):
            self.context.node = node
            return self.request(node, operation, payload)

        with patch.object(nc, 'wifi_sample', side_effect=lambda: self.status[self.context.node]), \
             patch.object(nc, 'boot_id', return_value=current):
            return nc.coordinate_wifi_recovery(
                self.controls[FIRST].config, action, boot, ATTEMPT, reason, call,
                observe=lambda: self.status[FIRST], current_boot=lambda: current,
            )

    def assert_unheld(self):
        for control in self.controls.values():
            self.assertIsNone(control.state['wifi_hold'])
            control.notify_wifi_recovery.assert_not_called()

    def test_two_mesh_replies_and_one_fresh_positive_are_required(self):
        self.unavailable.add(THIRD)
        self.assertFalse(self.coordinate())
        self.assert_unheld()
        self.unavailable.clear()
        self.status[SECOND] = (None, 0)
        self.assertFalse(self.coordinate())
        self.assert_unheld()
        self.assertFalse(any(action == 'reserve' for _, action in self.events))

    def test_disabled_and_wrong_boot_do_not_vote(self):
        self.controls[FIRST].config['wifi_recovery_enabled'] = False
        self.assertFalse(self.coordinate())
        self.controls[FIRST].config['wifi_recovery_enabled'] = True
        self.assertFalse(self.coordinate(current=NEW_BOOT))
        self.assertEqual(self.events, [])

    def test_short_uptime_or_restored_local_uplink_does_not_notify(self):
        self.status[FIRST] = ('down', 600)
        self.assertFalse(self.coordinate())
        self.status[FIRST] = ('up', 900)
        self.assertFalse(self.coordinate())
        self.assert_unheld()

    def test_partial_reservation_cannot_take_another_candidates_vote(self):
        existing = {**OWNER, 'node': THIRD}
        self.controls[SECOND].wifi_action('reserve', existing, MEMBERS[2]['private'])
        self.assertFalse(self.coordinate())
        self.assertEqual(self.controls[SECOND].state['wifi_hold'], existing)
        self.assertIsNone(self.controls[FIRST].state['wifi_hold'])
        self.controls[SECOND].notify_wifi_recovery.assert_not_called()

    def test_durable_votes_precede_notification_and_full_rejoin_releases(self):
        self.assertTrue(self.coordinate())
        self.assertEqual(self.events.count((SECOND, 'notify')), 1)
        self.controls[SECOND].notify_wifi_recovery.assert_called_once_with(FIRST, 'driver_crash')
        for node, control in self.controls.items():
            restored = nc.Control(control.config, control.path, reboot=Mock())
            self.assertEqual(restored.state['wifi_hold'], OWNER)
            self.controls[node] = restored
        self.assertFalse(self.coordinate('complete'))
        self.assertFalse(self.coordinate('complete', current=NEW_BOOT))
        self.status[FIRST] = ('up', 15)
        self.unavailable.add(SECOND)
        self.assertFalse(self.coordinate('complete', current=NEW_BOOT))
        self.unavailable.clear()
        self.assertTrue(self.coordinate('complete', current=NEW_BOOT))
        self.assertTrue(all(c.state['wifi_hold'] is None for c in self.controls.values()))

    def test_notification_failure_releases_votes(self):
        self.controls[SECOND].notify_wifi_recovery.side_effect = nc.Failure(503, 'Fixture delivery failed')
        self.assertFalse(self.coordinate())
        self.assertTrue(all(control.state['wifi_hold'] is None for control in self.controls.values()))

    def test_reboot_limit_notifies_one_survivor_without_taking_votes(self):
        self.status[THIRD] = ('up', 900)
        self.assertTrue(self.coordinate('notify-limit', reason=''))
        self.assertEqual([event for event in self.events if event[1] != 'status'], [(SECOND, 'notify')])
        self.controls[SECOND].notify_wifi_recovery.assert_called_once_with(FIRST, nc.WIFI_REBOOT_LIMIT)
        self.controls[THIRD].notify_wifi_recovery.assert_not_called()
        self.assertTrue(all(control.state['wifi_hold'] is None for control in self.controls.values()))

    def test_reboot_limit_message_calls_for_manual_intervention(self):
        control = self.controls[SECOND]
        control.config['wifi_recovery_ntfy_token'] = 'fixture'
        with patch.object(nc, 'HTTPConnection') as connection:
            connection.return_value.getresponse.return_value.__enter__.return_value.status = 204
            nc.Control.notify_wifi_recovery(control, FIRST, nc.WIFI_REBOOT_LIMIT)
        method, path, message, _ = connection.return_value.request.call_args.args
        self.assertEqual((method, path), ('POST', '/desk-events'))
        self.assertIn(FIRST, message)
        self.assertIn('3 automatic Wi-Fi reboots in 24 hours', message)
        self.assertIn('Manual intervention is required.', message)

    def test_release_cannot_clear_a_new_attempt_or_another_nodes_vote(self):
        control = self.controls[SECOND]
        control.wifi_action('reserve', OWNER, MEMBERS[0]['private'])
        with self.assertRaises(nc.Failure):
            control.wifi_action('release', OWNER, MEMBERS[2]['private'])
        control.wifi_action('release', {**OWNER, 'attempt': BOOT}, MEMBERS[0]['private'])
        self.assertEqual(control.state['wifi_hold'], OWNER)

    def test_stale_local_uplink_sample_is_unknown(self):
        with patch.object(nc.Path, 'read_text', side_effect=['900.0 0\n', 'up 894.99\n']):
            self.assertEqual(nc.wifi_sample(), (None, 0))
        with patch.object(nc.Path, 'read_text', side_effect=['900.0 0\n', 'up 895\n']):
            self.assertEqual(nc.wifi_sample(), ('up', 900))
