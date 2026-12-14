"""Profile, migration and quorum tests using only generated fixture settings."""
import base64
import hashlib
from copy import deepcopy
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[1]
FILES = ROOT / 'roles/desk_singbox_profile/files'
sys.path[:0] = [str(FILES), str(ROOT / 'roles/desk_monitoring/files')]
from config_journal import Failure, Journal, encoded
from prepare import prepare
from phone_profile import Profiles, parse_wireguard
from replicas import Replicas
from singbox_service import POLICY, page_policy, Handler, IngressServer, PeerServer, Service, ThreadedUnixServer, WireGuard

NETWORK = {
    'lan_dns': '192.0.2.53', 'home_dns': '198.51.100.53',
    'fakeip': {'inet4_range': '198.18.0.0/15', 'inet6_range': 'fc00::/18'},
    'wg_peer': {'address': 'vpn.example', 'port': 51820,
                'public_key': base64.b64encode(b'3' * 32).decode(),
                'allowed_ips': ['0.0.0.0/0']},
    'tun': {'address': ['172.19.0.1/30']}, 'home_cidrs': ['192.0.2.0/24', '198.51.100.0/24'],
}
ORIGIN = 'https://cluster.example'
PRIVATE = base64.b64encode(b'1' * 32).decode()
PSK = base64.b64encode(b'2' * 32).decode()
HOST_KEY = 'ssh-ed25519 ' + base64.b64encode(b'\0\0\0\x0bssh-ed25519\0\0\0\x20' + b'4' * 32).decode()
SETTINGS = {
    'home_domains': ['home.example'], 'home_ssids': ['Fixture Wi-Fi'],
    'company_domains': ['work.example'],
    'mac_ssh': {'server': '192.0.2.90', 'port': 22, 'user': 'fixture',
                'password': 'fixture "quoted" password', 'host_key': HOST_KEY,
                'host_key_algorithms': ['ssh-ed25519']},
    'devices': [{'id': '1' * 32, 'name': 'Fixture Android', 'platform': 'android',
                 'peer_id': '1', 'enabled': True, 'token': 'a' * 43}],
}
IPHONE = {'id': None, 'name': 'Fixture iPhone', 'platform': 'ios', 'peer_id': '2', 'enabled': True}
PEERS = [
    {'id': 1, 'name': 'Fixture Android', 'ipv4Address': '198.51.100.3', 'enabled': True},
    {'id': 2, 'name': 'Fixture iPhone', 'ipv4Address': '198.51.100.4', 'enabled': True},
]
BINARY = os.environ.get('SINGBOX_BIN') or shutil.which('sing-box')


def wireguard_config(index):
    return (f'[Interface]\nPrivateKey = {PRIVATE}\nAddress = {PEERS[index]["ipv4Address"]}/32, '
            f'2001:db8::{index + 3}/128\nMTU = 1420\n[Peer]\nPresharedKey = {PSK}\n').encode()


def native_fixture():
    responses = {'/api/client': encoded(PEERS)}
    for i, peer in enumerate(PEERS):
        responses[f'/api/client/{peer["id"]}/configuration'] = wireguard_config(i)
    native = Mock()
    native.request.side_effect = lambda path: (200, {}, responses[path]) if path in responses else (404, {}, b'')
    return native


def fixture_bundle(tmp, ips, profiles):
    legacy = profiles.document(SETTINGS, 'android', parse_wireguard(wireguard_config(0)))
    replacements = {PRIVATE: 'wg_private_key', PSK: 'wg_psk',
                    SETTINGS['mac_ssh']['password']: 'mac_ssh_password', HOST_KEY: 'mac_host_key'}
    template = json.dumps(legacy)
    for value, field in replacements.items():
        template = template.replace(json.dumps(value),
                                    '{{ singbox_phone_credentials.singbox_phone_' + field + ' | to_json }}')
    (tmp / 'legacy.j2').write_text(template)
    (tmp / 'values.yml').write_text(json.dumps({
        'singbox_phone_mac_ssh_password': SETTINGS['mac_ssh']['password'],
        'singbox_phone_mac_host_key': HOST_KEY, 'singbox_phone_token': SETTINGS['devices'][0]['token'],
    }))
    bundle = tmp / 'bundle'
    prepare(bundle, tmp / 'legacy.j2', tmp / 'values.yml', ips)
    return bundle


class ProfilesTest(unittest.TestCase):
    def test_parse_native_configuration_and_require_psk(self):
        result = parse_wireguard(wireguard_config(1))
        self.assertEqual(result, {'address': '198.51.100.4/32', 'private_key': PRIVATE, 'pre_shared_key': PSK})
        with self.assertRaises(Failure) as failure:
            parse_wireguard(wireguard_config(1).replace(b'PresharedKey', b'Ignored'))
        self.assertEqual(failure.exception.code, 422)

    def test_platforms_preserve_route_and_dns_behavior(self):
        profiles = Profiles(FILES, NETWORK, BINARY)
        for platform, peer in [('android', 0), ('ios', 1)]:
            with self.subTest(platform=platform):
                profile = profiles.document(SETTINGS, platform, parse_wireguard(wireguard_config(peer)))
                self.assertEqual(profile['dns']['final'], 'home-dns')
                self.assertNotIn('route_address', profile['inbounds'][0])
                self.assertEqual(profile['endpoints'][0]['mtu'], 1280)
                self.assertEqual(profile['dns']['rules'][0]['server'], 'company-dns')
                self.assertEqual(profile['dns']['rules'][2]['server'], 'lan-dns')
                self.assertEqual(profile['route']['rules'][5]['server'], 'home-dns')
                self.assertEqual(profile['route']['rules'][5]['strategy'], 'ipv4_only')
                self.assertEqual(profile['outbounds'][1]['detour'], 'home-wg')
                self.assertTrue(profile['experimental']['cache_file']['store_fakeip'])
                home_wifi = next(item for item in profile['route']['rule_set'] if item['tag'] == 'home-wifi')
                self.assertEqual(home_wifi['rules'][0]['network_type'], ['wifi'])
                self.assertEqual(profile['endpoints'][0]['address'], PEERS[peer]['ipv4Address'] + '/32')
                self.assertFalse(any('package_name' in rule for rule in profile['route']['rules']))
        profiles.platforms['android']['route_rules'].append({'package_name': ['example.fixture'], 'outbound': 'direct'})
        for platform in ('android', 'ios'):
            rules = profiles.document(SETTINGS, platform, parse_wireguard(wireguard_config(0)))['route']['rules']
            self.assertEqual(any('package_name' in rule for rule in rules), platform == 'android')

    @unittest.skipUnless(BINARY, 'Set SINGBOX_BIN to the sing-box 1.14.x binary')
    def test_both_platforms_and_empty_lists_pass_real_singbox(self):
        profiles = Profiles(FILES, NETWORK, BINARY)
        for platform, peer in [('android', 0), ('ios', 1)]:
            wireguard = parse_wireguard(wireguard_config(peer))
            self.assertIn('outbounds', json.loads(profiles.checked(SETTINGS, platform, wireguard)))
        empty_lists = {**SETTINGS, 'company_domains': [], 'home_domains': [], 'home_ssids': []}
        self.assertEqual(json.loads(profiles.checked(empty_lists, 'ios', wireguard))['route']['rule_set'], [])
        with self.assertRaisesRegex(Failure, 'sing-box rejected'):
            profiles.checked(SETTINGS, 'ios', {**wireguard, 'private_key': 'invalid'})


class PagePolicyTest(unittest.TestCase):
    def test_allows_only_the_rendered_inline_style_and_script(self):
        page = b'<style>a{}</style><script>b()</script><script src="/x.js"></script>'
        style = "'sha256-" + base64.b64encode(hashlib.sha256(b'a{}').digest()).decode() + "'"
        script = "'sha256-" + base64.b64encode(hashlib.sha256(b'b()').digest()).decode() + "'"
        self.assertEqual(page_policy(page), f"{POLICY}; style-src 'self' {style}; script-src 'self' {script}")
        self.assertEqual(page_policy(b'<p>plain</p>'), POLICY)


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=8)
        self.path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class ServiceTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        self.profiles = Profiles(FILES, NETWORK, BINARY)
        self.checker = self.enterContext(patch.object(self.profiles, 'checked',
                                         side_effect=lambda *args: encoded(self.profiles.document(*args))))
        self.native = native_fixture()
        self.replica = Mock()
        self.state = (1, deepcopy(SETTINGS))
        self.replica.snapshot.side_effect = lambda: self.state

        def save(revision, settings):
            self.assertEqual(revision, self.state[0])
            self.state = (revision + 1, settings)

        self.replica.save.side_effect = save
        self.cipher = Fernet(Fernet.generate_key())
        self.service = Service(self.replica, WireGuard(self.native), self.profiles, self.cipher)
        self.sock = self.tmp / 'profile.sock'
        self.server = ThreadedUnixServer(str(self.sock), Handler)
        self.server.is_peer, self.server.service = False, self.service
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, origin=ORIGIN, *, host='cluster.example',
                scheme='https', fetch_site='same-origin', connection=None):
        connection = connection or UnixConnection(self.sock)
        try:
            connection.request(method, path, encoded(body) if body is not None else None,
                               {'Host': host, 'X-Forwarded-Proto': scheme, 'Origin': origin,
                                'Sec-Fetch-Site': fetch_site, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
        finally:
            connection.close()

    def test_url_for_current_host_and_scheme_and_same_origin_writes(self):
        path = '/singbox/api/settings'
        direct = {'host': '192.168.1.186:8080', 'scheme': 'http'}
        origin = 'http://192.168.1.186:8080'
        status, public = self.request('GET', path, **direct)
        self.assertEqual(status, 200)
        relative = '/sb/' + 'a' * 43 + '/profile.json'
        self.assertEqual(public['settings']['devices'][0]['url'], origin + relative)
        self.assertEqual(self.public()['settings']['devices'][0]['url'], ORIGIN + relative)
        wanted = {'revision': public['revision'], **public['settings']}
        for invalid in (ORIGIN, 'https://192.168.1.186:8080', 'http://192.168.1.186', ''):
            self.assertEqual(self.request('POST', path, wanted, invalid, **direct)[0], 403)
        self.assertEqual(self.request('POST', path, wanted, origin, fetch_site='cross-site', **direct)[0], 403)
        self.assertEqual(self.request('POST', path, wanted, origin, fetch_site='same-site', **direct)[0], 403)
        self.replica.save.assert_not_called()
        status, saved = self.request('POST', path, wanted, origin, fetch_site='none', **direct)
        self.assertEqual(status, 200)
        self.assertEqual(saved['settings']['devices'][0]['url'], origin + relative)
        self.assertEqual(self.request('GET', path, host='not a host')[0], 400)

    def test_mesh_health_only_uses_local_revision_and_cannot_seed(self):
        server = IngressServer(('127.0.0.1', 0), Handler)
        server.service = self.service
        server.cluster_members = {'127.0.0.1'}
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for revision, code in ((0, 503), (1, 200)):
            self.replica.journal.status.return_value = {'revision': revision}
            self.assertEqual(self.request('GET', '/internal/ready',
                             connection=http.client.HTTPConnection(*server.server_address)), (code, None))
        self.assertEqual(self.request('POST', '/internal/seed', {},
                         connection=http.client.HTTPConnection(*server.server_address)), (404, None))
        self.replica.snapshot.assert_not_called()
        server.cluster_members = {'127.0.0.2'}
        with self.assertRaises(http.client.RemoteDisconnected):
            self.request('GET', '/internal/ready',
                         connection=http.client.HTTPConnection(*server.server_address))

    def public(self):
        status, body = self.request('GET', '/singbox/api/settings')
        self.assertEqual(status, 200)
        self.assertNotIn('password', body['settings']['mac_ssh'])
        self.assertNotIn('host_key', body['settings']['mac_ssh'])
        self.assertNotIn('token', body['settings']['devices'][0])
        return body

    def test_create_rotate_disable_remove_and_stale_revisions(self):
        previous = self.public()
        old = '/sb/' + 'a' * 43 + '/profile.json'
        self.assertEqual(self.request('GET', old)[0], 200)
        self.assertEqual(self.request('GET', '/sb/' + 'b' * 43 + '/profile.json')[0], 404)
        wanted = {'revision': previous['revision'], **previous['settings']}
        wanted['devices'][0]['rotate'] = True
        wanted['devices'].append(IPHONE)
        self.assertEqual(self.request('POST', '/singbox/api/settings', wanted, 'https://outside.example')[0], 403)
        status, new = self.request('POST', '/singbox/api/settings', wanted)
        self.assertEqual(status, 200)
        self.assertEqual(self.request('POST', '/singbox/api/settings', wanted)[0], 409)
        self.assertEqual(self.request('GET', old)[0], 404)
        android, ios = [device['url'].removeprefix(ORIGIN) for device in new['settings']['devices']]
        self.assertNotEqual(android, ios)
        self.assertEqual(self.request('GET', ios)[1]['endpoints'][0]['address'], '198.51.100.4/32')
        self.assertEqual(self.request('GET', android)[1]['outbounds'][1]['password'],
                         SETTINGS['mac_ssh']['password'])
        wanted = {'revision': new['revision'], **new['settings']}
        wanted['devices'][0]['enabled'] = False
        wanted['devices'].pop()
        self.assertEqual(self.request('POST', '/singbox/api/settings', wanted)[0], 200)
        self.assertEqual(self.request('GET', android)[0], 404)
        self.assertEqual(self.request('GET', ios)[0], 404)
        self.assertTrue(all(call.args[0].startswith('/api/client') for call in self.native.request.call_args_list))
        self.assertTrue(all(len(call.args) == 1 for call in self.native.request.call_args_list))

    def test_validator_failure_keeps_previously_published_profile(self):
        previous = self.public()
        previous_path = previous['settings']['devices'][0]['url'].removeprefix(ORIGIN)
        _, profile = self.request('GET', previous_path)
        wanted = {'revision': previous['revision'], **deepcopy(previous['settings'])}
        wanted['mac_ssh']['user'] = 'rejected'
        wanted['devices'][0]['rotate'] = True

        def check(settings, platform, wireguard):
            if settings['mac_ssh']['user'] == 'rejected':
                raise Failure(422, 'sing-box rejected a profile')
            return encoded(self.profiles.document(settings, platform, wireguard))

        self.checker.side_effect = check
        status, error = self.request('POST', '/singbox/api/settings', wanted)
        self.assertEqual(status, 422)
        self.assertIn('sing-box rejected', error['error'])
        self.replica.save.assert_not_called()
        self.assertEqual(self.public(), previous)
        self.assertEqual(self.request('GET', previous_path), (200, profile))

    def test_migration_is_checked_and_idempotent(self):
        self.state = (0, None)
        bundle = fixture_bundle(self.tmp, ['127.0.0.2', '127.0.0.3', '127.0.0.4'], self.profiles)
        key = json.loads((bundle / 'identity.json').read_bytes())['key']
        self.service.cipher = Fernet(key)
        seed = (bundle / 'seed.enc').read_bytes()
        self.assertNotIn(SETTINGS['mac_ssh']['password'].encode(), seed)
        content = json.loads(self.service.cipher.decrypt(seed))
        for value in (PRIVATE, PSK):
            self.assertNotIn(value, json.dumps(content))
        incorrect = deepcopy(content)
        incorrect['legacy']['route']['final'] = 'mac-ssh'
        with self.assertRaisesRegex(Failure, 'differs from the legacy profile'):
            self.service.migrate(self.service.cipher.encrypt(encoded(incorrect)))
        self.replica.save.assert_not_called()
        content['legacy']['outbounds'][1]['host_key_algorithms'] = ['ssh-ed25519']
        self.service.migrate(self.service.cipher.encrypt(encoded(content)))
        self.assertEqual(self.state[1]['devices'][0]['peer_id'], '1')
        self.service.migrate(seed)
        self.replica.save.assert_called_once()


class ReplicationTest(unittest.TestCase):
    def test_tls_quorum_recovery_and_encrypted_checkpoints(self):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            members = {'node1': '127.0.0.2', 'node2': '127.0.0.3', 'node3': '127.0.0.4'}
            profiles = Profiles(FILES, NETWORK, BINARY)
            bundle = fixture_bundle(tmp, list(members.values()), profiles)
            identity = json.loads((bundle / 'identity.json').read_text())
            key = base64.urlsafe_b64decode(identity['key'])
            cipher = Fernet(identity['key'])
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(bundle / 'tls.crt', bundle / 'tls.key')
            with socket.socket() as reservation:
                reservation.bind((members['node1'], 0))
                port = reservation.getsockname()[1]
            with patch('replicas.PORT', port):
                replicas = {}
                servers = {}
                threads = []

                def start(node):
                    server = PeerServer((members[node], port), Handler)
                    server.tls_context, server.is_peer = context, True
                    server.service = Mock(replicas=replicas[node])
                    servers[node] = server
                    thread = threading.Thread(target=server.serve_forever, daemon=True)
                    thread.start()
                    threads.append(thread)

                def stop(node):
                    server = servers.pop(node)
                    server.shutdown()
                    server.server_close()

                try:
                    for node in members:
                        journal = Journal(tmp / f'{node}.enc', cipher, node, members, key)
                        journal.initialize(None)
                        replicas[node] = Replicas(journal, node, members, key, str(bundle / 'tls.crt'))
                        start(node)
                    first, second, third = replicas.values()
                    self.assertEqual(first.snapshot(), (0, None))
                    first.save(0, SETTINGS)
                    self.assertEqual(third.snapshot(), (1, SETTINGS))
                    stop('node3')
                    rotated = deepcopy(SETTINGS)
                    rotated['devices'][0]['token'] = 'z' * 43
                    second.save(1, rotated)
                    stop('node2')
                    with self.assertRaisesRegex(Failure, 'Two sing-box nodes'):
                        first.snapshot()
                    start('node3')
                    self.assertEqual(third.snapshot(), (2, rotated))
                    # Recover a value accepted by a quorum before the coordinator sent its commit.
                    proposal = {'revision': 3, 'ballot': [1, 'node1'], 'value': SETTINGS}
                    first.peer('promise', proposal)
                    third.peer('promise', proposal)
                    first.peer('accept', proposal)
                    third.peer('accept', proposal)
                    self.assertEqual(third.snapshot(), (3, SETTINGS))
                    start('node2')
                    self.assertEqual(second.snapshot(), (3, SETTINGS))
                    for node in members:
                        ciphertext = (tmp / f'{node}.enc').read_bytes()
                        self.assertNotIn(SETTINGS['mac_ssh']['password'].encode(), ciphertext)
                        self.assertNotIn(SETTINGS['devices'][0]['token'].encode(), ciphertext)
                        reopened = Journal(tmp / f'{node}.enc', cipher, node, members, key)
                        self.assertEqual(reopened.status(True)['value'], SETTINGS)
                finally:
                    for node in list(servers):
                        stop(node)
                    for replica in replicas.values():
                        replica.pool.shutdown()
                    for thread in threads:
                        thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
