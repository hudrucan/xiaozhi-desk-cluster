#!/usr/bin/env python3
"""Prepare the private migration bundle once, on the deployment controller."""
import argparse
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile

import yaml
from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

LEGACY_VARIABLE = re.compile(r'{{\s*singbox_phone_credentials\.'
                             r'singbox_phone_(?:wg_private_key|wg_psk|mac_ssh_password|mac_host_key)'
                             r'\s*\|\s*to_json\s*}}')


def extract(template, credentials):
    # The legacy substitutions were entire JSON values. Private WireGuard values
    # come exclusively from wg-easy at runtime, including for first activation.
    legacy = json.loads(LEGACY_VARIABLE.sub('""', template))
    endpoint, = legacy['endpoints']
    peer, = endpoint['peers']
    dns = {server['tag']: server for server in legacy['dns']['servers']}
    route = legacy['route']
    rules = {item['tag']: item['rules'][0] for item in route['rule_set']}
    mac = next(outbound for outbound in legacy['outbounds'] if outbound['tag'] == 'mac-ssh')
    network = {
        'lan_dns': dns['lan-dns']['server'],
        'home_dns': dns['home-dns']['server'],
        'fakeip': {key: dns['company-dns'][key] for key in ('inet4_range', 'inet6_range')},
        'wg_peer': {key: peer[key] for key in ('address', 'port', 'public_key', 'allowed_ips')},
        'tun': {'address': legacy['inbounds'][0]['address']},
        'home_cidrs': next(rule['ip_cidr'] for rule in route['rules'] if rule.get('outbound') == 'home-wg'),
    }
    algorithms = mac['host_key_algorithms']
    settings = {
        'home_domains': rules['home-domains']['domain_suffix'],
        'home_ssids': rules['home-wifi']['wifi_ssid'],
        'company_domains': rules['company-domains']['domain_suffix'],
        'mac_ssh': {
            'server': mac['server'], 'port': mac['server_port'], 'user': mac['user'],
            'password': credentials['singbox_phone_mac_ssh_password'],
            'host_key': credentials['singbox_phone_mac_host_key'],
            'host_key_algorithms': [algorithms] if isinstance(algorithms, str) else algorithms,
        },
        'devices': [{
            'id': secrets.token_hex(16), 'name': 'Fold6', 'platform': 'android', 'peer_id': None,
            'token': credentials['singbox_phone_token'], 'enabled': True,
        }],
    }
    for item, field in ((endpoint, 'private_key'), (peer, 'pre_shared_key'),
                        (mac, 'password'), (mac, 'host_key')):
        item[field] = ''
    return network, {'settings': settings, 'legacy': legacy,
                     'fold6_address': str(ipaddress.ip_interface(endpoint['address']).ip)}


def prepare(output, template_path, credentials_path, ips):
    if output.is_dir():
        if not all((output / name).is_file() for name in ('identity.json', 'tls.crt', 'tls.key')):
            raise ValueError('Incomplete identity')
        return
    network, seed = extract(template_path.read_text(), yaml.safe_load(credentials_path.read_text()))
    key = Fernet.generate_key()
    cert_key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'desk-singbox-peers')])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(cert_key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))
                                                    for ip in ips]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(cert_key, hashes.SHA256())
    )
    os.umask(0o077)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix='.singbox-') as temp:
        bundle = Path(temp) / 'bundle'
        bundle.mkdir(mode=0o700)
        (bundle / 'identity.json').write_text(json.dumps({'key': key.decode(), 'network': network}))
        (bundle / 'tls.crt').write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        (bundle / 'tls.key').write_bytes(cert_key.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        (bundle / 'seed.enc').write_bytes(Fernet(key).encrypt(json.dumps(seed).encode()))
        bundle.rename(output)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('output', type=Path)
    parser.add_argument('template', type=Path)
    parser.add_argument('credentials', type=Path)
    parser.add_argument('ips', nargs=3)
    args = parser.parse_args()
    try:
        prepare(args.output, args.template, args.credentials, args.ips)
    except Exception:
        sys.exit('Unable to prepare the private sing-box migration or identity')


if __name__ == '__main__':
    main()
