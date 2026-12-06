import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'files' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bootstrap = load('bootstrap')
probe = load('monitoring_probe')
proxy = load('install_proxy')
NODES = {'deskb1x': '10.10.10.11', 'deskb2x': '10.10.10.12', 'deskb3x': '10.10.10.13'}
CREDENTIALS = {'email': 'admin@desk.cluster', 'password': 'dummy-test-password-of-sufficient-length'}


class FakeHub:
    def __init__(self):
        self.token = None
        self.first = True
        self.records = []
        self.writes = []

    def call(self, path, body=None):
        if path.endswith('first-run'):
            return {'firstRun': self.first}
        if path.endswith('create-user'):
            self.first = False
            self.writes.append(path)
            return {}
        if path.endswith('auth-refresh'):
            raise bootstrap.urllib.error.HTTPError(path,401,'fixture auth required',{},None)
        if path.endswith('auth-with-password'):
            return {'token': 'fake-token', 'record': {'id': 'user'}}
        if path.endswith('/info'):
            return {'key': 'ssh-ed25519 AAAATESTKEY'}
        if path.endswith('systems/records'):
            self.writes.append(path)
            record = dict(body, id=str(len(self.records)))
            self.records.append(record)
            return record
        if 'systems/records?' in path:
            return {'items': self.records}
        raise AssertionError(path)


class MonitoringTests(unittest.TestCase):
    def test_bootstrap_is_idempotent_and_never_resets_passwords(self):
        hub = FakeHub()
        first = bootstrap.reconcile(hub, NODES, CREDENTIALS)
        writes = len(hub.writes)
        second = bootstrap.reconcile(hub, NODES, CREDENTIALS)
        self.assertTrue(first['changed'])
        self.assertFalse(second['changed'])
        self.assertEqual(writes, len(hub.writes))
        self.assertEqual({item['host'] for item in hub.records}, set(NODES.values()))

    def test_auto_login_rerun_retains_existing_account_without_password_login(self):
        class NativeHub(FakeHub):
            def call(self,path,body=None):
                if path.endswith('auth-refresh'):
                    return {'token':'fake-native','record':{'id':'existing-user'}}
                if path.endswith('auth-with-password'):
                    raise AssertionError('Existing auto-login must not use bootstrap credentials')
                return super().call(path,body)
        hub=NativeHub();hub.first=False
        bootstrap.reconcile(hub,NODES,CREDENTIALS)
        self.assertTrue(all(r['users']==['existing-user'] for r in hub.records))
        self.assertFalse(any(p.endswith('create-user') for p in hub.writes))

    def test_existing_membership_drift_rejected_without_mutation(self):
        hub = FakeHub()
        bootstrap.reconcile(hub, NODES, CREDENTIALS)
        hub.records[0]['host'] = '192.168.1.1'
        writes = len(hub.writes)
        with self.assertRaises(ValueError):
            bootstrap.reconcile(hub, NODES, CREDENTIALS)
        self.assertEqual(writes, len(hub.writes))

    def test_endpoint_input_is_restricted_to_complete_private_membership(self):
        bootstrap.validate({'nodes': NODES, 'credentials': CREDENTIALS}, '10.10.10.11')
        with self.assertRaises(ValueError):
            bootstrap.validate({'nodes': dict(NODES, deskb1x='127.0.0.1'), 'credentials': CREDENTIALS}, '127.0.0.1')

    def test_proxy_is_idempotent_and_preserves_non_monitoring_routes(self):
        current = 'frontend xiaozhi_settings\n    http-request deny deny_status 404 if { path_beg /internal/ }\n    default_backend xiaozhi_control_planes\nbackend xiaozhi_control_planes\n    server deskb1x 10.10.10.11:8004 check\n'
        backend = 'backend desk_monitoring_hubs\n    server deskb1x 10.10.10.11:8090 check\n'
        updated = proxy.candidate(current, backend)
        self.assertEqual(proxy.candidate(updated, backend), updated)
        self.assertEqual(probe.normalize_config(updated), current)
        self.assertLess(updated.index('deny deny_status'), updated.index('use_backend desk_monitoring'))

    def test_vpn_survives_other_ui_updates(self):
        current='frontend xiaozhi_settings\n    http-request deny deny_status 404 if { path_beg /internal/ }\n    default_backend xiaozhi_control_planes\n'
        updated=proxy.candidate(current,'backend desk_monitoring_hubs','backend desk_adguard_ui','backend desk_dashboard', 'backend desk_vpn_ui')
        rerun=proxy.candidate(updated,'backend desk_monitoring_hubs')
        self.assertEqual(updated,rerun)
        self.assertIn('path_beg /dns /monitor /vpn',rerun)
        self.assertIn('use_backend desk_vpn_ui',rerun)
        self.assertEqual(rerun.count('backend desk_vpn_ui\n'),1)

    def test_network_survives_other_service_route_composition(self):
        current='frontend xiaozhi_settings\n    default_backend xiaozhi_control_planes\n'
        updated=proxy.candidate(current,'backend desk_monitoring_hubs','backend desk_adguard_ui','backend desk_dashboard','backend desk_vpn_ui','backend desk_network')
        rerun=proxy.candidate(updated,'backend desk_monitoring_hubs')
        self.assertEqual(updated,rerun)
        self.assertEqual(rerun.count('use_backend desk_network '),1)
        self.assertIn('path_beg /dns /monitor /network /vpn',rerun)

    def test_legacy_interleaving_is_normalized_without_hiding_route_drift(self):
        settings = (
            'frontend xiaozhi_settings\n'
            '# BEGIN DESK NETWORK ROUTE\n'
            '    http-request redirect location /network/ code 302 if { path /network }\n'
            '    use_backend desk_network if { path_beg /network/ }\n'
            '# END DESK NETWORK ROUTE\n'
            '# BEGIN DESK VPN UI ROUTE\n'
            '    http-request redirect location /vpn/ code 302 if { path /vpn }\n'
            '    use_backend desk_vpn_ui if { path_beg /vpn/ }\n'
            '# END DESK VPN UI ROUTE\n'
            '    default_backend xiaozhi_control_planes\n'
        )
        camera_switch = '    use_backend desk_camera_delivery_deskb1x if { path_beg /desk-camera-media/v1/deskb1x/ }\n'
        camera_deny = '    http-request deny if { path_beg /desk-camera-media/ } !{ path_reg ^/desk-camera-media/v1/ }\n'
        old = (settings + '# BEGIN DESK HOME ASSISTANT\nfrontend desk_homeassistant_ui\n'
               + camera_switch + camera_deny + '    default_backend desk_homeassistant_core\n'
               '# END DESK HOME ASSISTANT\n'
               '# BEGIN DESK VPN UI BACKEND\nbackend desk_vpn_ui\n# END DESK VPN UI BACKEND\n'
               '# BEGIN DESK NETWORK BACKEND\nbackend desk_network\n# END DESK NETWORK BACKEND\n')
        updated = proxy.candidate(old, 'backend desk_monitoring_hubs\n')
        self.assertLess(updated.index(camera_deny), updated.index(camera_switch))
        self.assertLess(updated.index('path /vpn }'), updated.index('use_backend desk_network'))
        self.assertEqual(probe.normalize_config(updated), probe.normalize_config(old))
        drift = updated.replace('use_backend desk_network if { path_beg /network/ }',
                                'use_backend desk_network if { path_beg / }')
        self.assertNotEqual(probe.normalize_config(drift), probe.normalize_config(old))

    def test_only_monitoring_haproxy_changes_are_allowed(self):
        snapshot = {'units': {'keepalived': {'MainPID': '1', 'ActiveState': 'active'}}, 'digests': {'/etc/haproxy/haproxy.cfg': 'old', '/etc/resolv.conf': 'same'}, 'haproxy_base': 'same'}
        new = {**snapshot, 'digests': {**snapshot['digests'], '/etc/haproxy/haproxy.cfg': 'new'}}
        probe.guard(snapshot, new, after_proxy=True)
        with self.assertRaises(ValueError):
            probe.guard(snapshot, new)
        for bad in ({**new, 'haproxy_base': 'changed'}, {**new, 'units': {}}):
            with self.assertRaises(ValueError):
                probe.guard(snapshot, bad, after_proxy=True)


if __name__ == '__main__':
    unittest.main()
