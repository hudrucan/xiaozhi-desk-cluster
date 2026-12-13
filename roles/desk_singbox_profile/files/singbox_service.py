#!/usr/bin/env python3
"""Desktop administration and phone downloads behind the cluster ingress."""
import argparse
import base64
import hashlib
from contextlib import suppress
import copy
import hmac
import http.server
import json
import logging
import os
from pathlib import Path
import re
import secrets
import socketserver
import ssl
import sys
import threading
from urllib.parse import urlsplit

from cryptography.fernet import Fernet, InvalidToken

from config_journal import Failure, Journal, digest, encoded
from phone_profile import LISTS, PEER_ID, TOKEN, WRITE_ONLY, Profiles, parse_wireguard, require, validate_settings
from replicas import LIMIT, PORT, Replicas, load_document

ROOT = Path(__file__).resolve().parent
POLICY = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"


def page_policy(page):
    """Allow exactly the inline shell style and theme script rendered into the page."""
    allowed = {'style': [], 'script': []}
    for tag, body in re.findall(rb'<(style|script)>(.*?)</\1>', page, re.S):
        allowed[tag.decode()].append("'sha256-%s'" % base64.b64encode(hashlib.sha256(body).digest()).decode())
    return POLICY + ''.join(f"; {tag}-src 'self' {' '.join(hashes)}" for tag, hashes in allowed.items() if hashes)


DOWNLOAD = re.compile(rf'/sb/({TOKEN.pattern})/profile\.json')
HTTP_PORT = 51857
HTTP_HOST = re.compile(r'(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]+)?')
ASSETS = {'/singbox/': ('index.html', 'text/html; charset=utf-8'),
          '/singbox/app.js': ('app.js', 'text/javascript; charset=utf-8')}
LOG = logging.getLogger('desk-singbox')


class WireGuard:
    def __init__(self, native):
        self.native = native

    def get(self, path):
        try:
            code, _, body = self.native.request(path)
        except (OSError, ValueError, Failure) as exc:
            raise Failure(503, 'The WireGuard client API is unavailable') from exc
        if code == 404:
            raise Failure(422, 'The selected WireGuard peer is missing')
        if code != 200:
            raise Failure(503, 'The WireGuard client API is unavailable')
        return body

    def peers(self):
        peers = []
        for peer in json.loads(self.get('/api/client')):
            peer_id = str(peer['id'])
            if PEER_ID.fullmatch(peer_id):
                peers.append({'id': peer_id, 'name': peer['name'], 'address': peer['ipv4Address'],
                              'enabled': peer['enabled'] is True})
        return peers

    def configuration(self, peer_id):
        if not PEER_ID.fullmatch(peer_id):
            raise Failure(422, 'The selected WireGuard peer is invalid')
        return parse_wireguard(self.get(f'/api/client/{peer_id}/configuration'))


class Service:
    def __init__(self, replicas, wireguard, profiles, cipher):
        self.replicas, self.wireguard, self.profiles = replicas, wireguard, profiles
        self.cipher = cipher

    def public_settings(self, origin):
        revision, settings = self.replicas.snapshot()
        settings = copy.deepcopy(settings)
        if settings is not None:
            for field in WRITE_ONLY:
                del settings['mac_ssh'][field]
            for device in settings['devices']:
                device['url'] = f"{origin}/sb/{device.pop('token')}/profile.json"
        return {'revision': revision, 'settings': settings}

    def save(self, submission, origin):
        revision, previous = self.replicas.snapshot()
        if previous is None:
            raise Failure(503, 'The initial Fold6 profile has not been migrated')
        require(type(submission.get('revision')) is int, 'Invalid settings revision')
        if submission['revision'] != revision:
            raise Failure(409, 'Settings changed on another node. Reload and try again.')
        wanted = {field: submission[field] for field in (*LISTS, 'mac_ssh', 'devices')}
        old_devices = {device['id']: device for device in previous['devices']}
        mac = wanted['mac_ssh']
        for field in WRITE_ONLY:
            if mac.get(field, '') == '':
                mac[field] = previous['mac_ssh'][field]
        require(isinstance(wanted['devices'], list), 'Invalid devices')
        devices = []
        for incoming in wanted['devices']:
            device = {field: incoming[field] for field in ('id', 'name', 'platform', 'peer_id', 'enabled')}
            old = old_devices.get(device['id'])
            require(old is not None or device['id'] is None, 'Unknown device')
            require(type(incoming.get('rotate', False)) is bool, 'Invalid token rotation')
            if old is None:
                device['id'] = secrets.token_hex(16)
            device['token'] = secrets.token_urlsafe(32) if old is None or incoming.get('rotate') else old['token']
            devices.append(device)
        wanted['devices'] = devices
        validate_settings(wanted)
        self.check_devices(wanted)
        if digest(wanted) != digest(previous):
            self.replicas.save(revision, wanted)
        return self.public_settings(origin)

    def check_devices(self, wanted):
        enabled = [device for device in wanted['devices'] if device['enabled']]
        if not enabled:
            return
        available = {peer['id'] for peer in self.wireguard.peers() if peer['enabled']}
        for index, device in enumerate(wanted['devices'], start=1):
            if not device['enabled']:
                continue
            if device['peer_id'] not in available:
                raise Failure(422, f'Device {index} needs an enabled WireGuard peer')
            try:
                wireguard = self.wireguard.configuration(device['peer_id'])
                self.profiles.checked(wanted, device['platform'], wireguard)
            except Failure as exc:
                raise Failure(exc.code, f'Device {index}. {exc.message}') from exc

    def migrate(self, raw):
        revision, settings = self.replicas.snapshot()
        if settings is not None:
            return
        try:
            seed = json.loads(self.cipher.decrypt(raw))
        except InvalidToken as exc:
            raise Failure(400, 'Invalid migration package') from exc
        matches = [peer for peer in self.wireguard.peers()
                   if peer['address'] == seed['fold6_address'] and peer['enabled']]
        if len(matches) != 1:
            raise Failure(422, 'The Fold6 WireGuard peer could not be identified')
        wanted = seed['settings']
        wanted['devices'][0]['peer_id'] = matches[0]['id']
        validate_settings(wanted)
        wireguard = self.wireguard.configuration(matches[0]['id'])
        profile = self.profiles.document(wanted, 'android', wireguard)
        for document in (seed['legacy'], profile):
            document['endpoints'][0]['private_key'] = ''
            document['endpoints'][0]['peers'][0]['pre_shared_key'] = ''
            outbound = document['outbounds'][1]
            for field in WRITE_ONLY:
                outbound[field] = ''
            if isinstance(outbound['host_key_algorithms'], str):
                outbound['host_key_algorithms'] = [outbound['host_key_algorithms']]
        if profile != seed['legacy']:
            raise Failure(422, 'The rendered Fold6 profile differs from the legacy profile')
        self.profiles.checked(wanted, 'android', wireguard)
        self.replicas.save(revision, wanted)

    def download(self, token):
        _, settings = self.replicas.snapshot()
        for device in (settings or {}).get('devices', []):
            if hmac.compare_digest(token, device['token']) and device['enabled']:
                wireguard = self.wireguard.configuration(device['peer_id'])
                return self.profiles.checked(settings, device['platform'], wireguard)
        raise Failure(404, '')


class ThreadedUnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    request_queue_size = 32
    is_peer = False
    is_control = True


class IngressServer(http.server.ThreadingHTTPServer):
    request_queue_size = 32
    is_peer = False
    is_control = False

    def verify_request(self, _request, address):
        return address[0] in self.cluster_members


class PeerServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 32

    def get_request(self):
        connection, address = super().get_request()
        return self.tls_context.wrap_socket(connection, server_side=True,
                                            do_handshake_on_connect=False), address


class Handler(http.server.BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, *_args):
        pass

    def send(self, status, payload=b'', content_type='application/json', policy=POLICY):
        if not isinstance(payload, bytes):
            payload = encoded(payload)
        self.send_response(status)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Security-Policy', policy)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(payload)))
        with suppress(BrokenPipeError, ConnectionResetError, TimeoutError):
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(payload)

    def read_body(self, limit):
        size = int(self.headers.get('Content-Length', '-1'))
        if not 0 <= size <= limit or self.headers.get('Transfer-Encoding'):
            raise Failure(413, 'Invalid request size')
        return self.rfile.read(size)

    def request_origin(self):
        hosts = self.headers.get_all('Host', [])
        if len(hosts) != 1 or not HTTP_HOST.fullmatch(hosts[0]):
            raise Failure(400, 'Invalid request host')
        # HAProxy overwrites this header from the transport. During rollout the
        # private Unix socket also accepts the existing Caddy reverse proxy.
        scheme = 'https' if self.headers.get('X-Forwarded-Proto') == 'https' else 'http'
        return f'{scheme}://{hosts[0]}'

    def route(self):
        service = self.server.service
        path = self.path
        if self.server.is_peer:
            if self.command != 'POST' or path not in ('/peer/status', '/peer/promise',
                                                       '/peer/accept', '/peer/commit'):
                raise Failure(404, '')
            raw = self.read_body(LIMIT)
            service.replicas.authenticate(self.client_address[0], path, self.headers, raw)
            self.send(200, service.replicas.peer(path[6:], load_document(raw)))
            return
        if self.command == 'GET':
            if path == '/internal/ready':
                if self.server.is_control:
                    revision, settings = service.replicas.snapshot()
                    self.send(200, {'revision': revision, 'migrated': settings is not None})
                else:
                    self.send(200 if service.replicas.journal.status()['revision'] > 0 else 503)
                return
            match = DOWNLOAD.fullmatch(path)
            if match:
                self.send(200, service.download(match[1]))
                return
            if path in ASSETS:
                filename, mime = ASSETS[path]
                body = (ROOT / filename).read_bytes()
                self.send(200, body, mime, page_policy(body) if mime.startswith('text/html') else POLICY)
                return
            if path == '/singbox/api/settings':
                self.send(200, service.public_settings(self.request_origin()))
                return
            if path == '/singbox/api/peers':
                self.send(200, {'peers': service.wireguard.peers()})
                return
        if self.command == 'POST' and path == '/internal/seed' and self.server.is_control:
            service.migrate(self.read_body(LIMIT))
            self.send(204)
            return
        if self.command == 'POST' and path == '/singbox/api/settings':
            origin = self.request_origin()
            incoming = urlsplit(self.headers.get('Origin', ''))
            if (incoming.scheme != urlsplit(origin).scheme
                    or incoming.netloc != self.headers['Host']
                    or self.headers.get('Sec-Fetch-Site', 'same-origin') not in ('same-origin', 'none')
                    or self.headers.get_content_type() != 'application/json'):
                raise Failure(403, 'Same-origin settings update required')
            self.send(200, service.save(load_document(self.read_body(LIMIT // 2)), origin))
            return
        raise Failure(404, '')

    def dispatch(self):
        try:
            self.route()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Failure as exc:
            self.send(exc.code, {'error': exc.message} if exc.message else b'')
        except (ValueError, KeyError, TypeError, AttributeError):
            self.send(400, {'error': 'Invalid sing-box request'})
        except Exception:
            LOG.warning('A sing-box request failed')
            self.send(503, {'error': 'The sing-box service is temporarily unavailable'})

    do_GET = do_POST = do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = dispatch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('config', type=Path)
    args = parser.parse_args()
    config = json.loads(args.config.read_bytes())
    credentials = Path(os.environ['CREDENTIALS_DIRECTORY'])
    identity = json.loads((credentials / 'identity.json').read_bytes())
    vpn = json.loads((credentials / 'vpn.json').read_bytes())
    sys.path.append('/usr/local/libexec/desk-vpn-ui')
    from sync import Native

    key = base64.urlsafe_b64decode(identity['key'])
    cipher = Fernet(identity['key'])
    journal = Journal(Path('/var/lib/desk-singbox/journal.enc'), cipher,
                      config['node'], config['members'], key)
    # Bootstrap from the neutral checkpoint. The first device must pass the same
    # quorum protocol as later writes, even on the initial install.
    if journal.status()['revision'] < 0:
        journal.initialize(None)
    certificate = credentials / 'tls.crt'
    replicas = Replicas(journal, config['node'], config['members'], key, str(certificate))
    profiles = Profiles(ROOT, identity['network'], config['binary'])
    service = Service(replicas, WireGuard(Native(vpn)), profiles, cipher)

    local_ip = config['members'][config['node']]
    peer = PeerServer((local_ip, PORT), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certificate, credentials / 'tls.key')
    peer.tls_context = context
    peer.service, peer.is_peer = service, True
    threading.Thread(target=peer.serve_forever, daemon=True).start()

    ingress = IngressServer((local_ip, HTTP_PORT), Handler)
    ingress.service = service
    ingress.cluster_members = set(config['members'].values())
    threading.Thread(target=ingress.serve_forever, daemon=True).start()

    path = Path('/run/desk-singbox/http.sock')
    path.unlink(missing_ok=True)
    with ThreadedUnixServer(str(path), Handler) as control:
        control.service = service
        path.chmod(0o660)
        control.serve_forever()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, format='%(message)s')
    main()
