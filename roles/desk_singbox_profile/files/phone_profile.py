"""Input validation and secret-free construction of device profiles."""
import base64
import binascii
import ipaddress
import json
import re
import subprocess
from pathlib import Path

from config_journal import Failure, encoded

TOKEN = re.compile(r'[A-Za-z0-9_-]{32,128}')
PEER_ID = re.compile(r'[1-9][0-9]{0,9}')
DOMAIN = re.compile(r'\.?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*'
                    r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.?', re.I | re.ASCII)
LISTS = ('home_domains', 'home_ssids', 'company_domains')
WRITE_ONLY = ('password', 'host_key')
MAX_DEVICES = 32


def require(condition, message):
    if not condition:
        raise Failure(400, message)


def string(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit
            and value.isprintable() and bool(value.strip()))


def validate_settings(settings):
    require(set(settings) == {*LISTS, 'mac_ssh', 'devices'}, 'Invalid settings')
    for field in LISTS:
        entries = settings[field]
        require(isinstance(entries, list) and len(entries) <= 128, 'Too many list entries')
        for entry in entries:
            valid = string(entry, 32 if field == 'home_ssids' else 253)
            if valid and field != 'home_ssids':
                valid = DOMAIN.fullmatch(entry)
            require(valid, 'Invalid SSID or domain suffix')
        require(len(set(entries)) == len(entries), 'Duplicate list entries')
    mac = settings['mac_ssh']
    require(set(mac) == {'server', 'port', 'user', *WRITE_ONLY, 'host_key_algorithms'},
            'Invalid Mac SSH settings')
    require(string(mac['server'], 253) and string(mac['user'], 256), 'Enter a Mac SSH server and user')
    require(type(mac['port']) is int and 1 <= mac['port'] <= 65535, 'Invalid Mac SSH port')
    require(all(string(mac[field], 4096) for field in WRITE_ONLY), 'Enter the Mac SSH password and host key')
    algorithms = mac['host_key_algorithms']
    require(isinstance(algorithms, list) and 1 <= len(algorithms) <= 16
            and all(string(item, 128) for item in algorithms), 'Enter an SSH host key algorithm')
    devices = settings['devices']
    require(isinstance(devices, list) and len(devices) <= MAX_DEVICES, 'Too many devices')
    ids, peers, tokens = set(), set(), set()
    for device in devices:
        require(set(device) == {'id', 'name', 'platform', 'peer_id', 'token', 'enabled'},
                'Invalid device fields')
        require(isinstance(device['id'], str) and re.fullmatch('[0-9a-f]{32}', device['id']),
                'Invalid device ID')
        require(string(device['name'], 64), 'Enter a device name')
        require(device['platform'] in ('android', 'ios'), 'Choose Android or iOS')
        require(isinstance(device['peer_id'], str) and PEER_ID.fullmatch(device['peer_id']),
                'Choose an existing WireGuard peer')
        require(isinstance(device['token'], str) and TOKEN.fullmatch(device['token']),
                'Invalid profile token')
        require(type(device['enabled']) is bool, 'Invalid device status')
        require(device['id'] not in ids and device['peer_id'] not in peers
                and device['token'] not in tokens, 'Each device needs a separate WireGuard peer')
        ids.add(device['id'])
        peers.add(device['peer_id'])
        tokens.add(device['token'])


def parse_wireguard(raw):
    """Read only the client address, PSK and private key from a wg-quick download."""
    fields = {'Interface': {}, 'Peer': {}}
    section = None
    try:
        for line in raw.decode().splitlines():
            line = line.split('#', 1)[0].strip()
            if not line:
                continue
            if line.startswith('[') and line.endswith(']'):
                section = line[1:-1]
                continue
            key, value = (part.strip() for part in line.split('=', 1))
            fields[section][key] = value
        private = fields['Interface']['PrivateKey']
        psk = fields['Peer']['PresharedKey']
        for key in (private, psk):
            if len(base64.b64decode(key, validate=True)) != 32:
                raise ValueError
        addresses = [ipaddress.ip_interface(part.strip())
                     for part in fields['Interface']['Address'].split(',')]
        address, = (str(address) for address in addresses if address.version == 4)
    except (KeyError, ValueError, binascii.Error) as exc:
        raise Failure(422, 'The WireGuard peer needs an IPv4 address, private key and PSK') from exc
    return {'address': address, 'private_key': private, 'pre_shared_key': psk}


class Profiles:
    def __init__(self, directory, network, binary):
        directory = Path(directory)
        self.base = json.loads((directory / 'common.json').read_bytes())
        self.platforms = {
            platform: json.loads((directory / f'{platform}.json').read_bytes())
            for platform in ('android', 'ios')
        }
        self.network = network
        self.binary = binary

    def document(self, settings, platform, wireguard):
        # Round-tripping the generic skeleton prevents sharing mutable profile objects.
        profile = json.loads(json.dumps(self.base))
        network = self.network
        dns = profile['dns']
        dns['servers'][1]['server'] = network['lan_dns']
        dns['servers'][2]['server'] = network['home_dns']
        dns['servers'][3].update(network['fakeip'])
        endpoint = profile['endpoints'][0]
        endpoint.update(address=wireguard['address'], private_key=wireguard['private_key'])
        endpoint['peers'][0].update(network['wg_peer'], pre_shared_key=wireguard['pre_shared_key'])
        # Only home and fake-IP traffic enters the tunnel; other traffic and DNS stay on the phone network.
        fakeip = [network['fakeip'][key] for key in ('inet4_range', 'inet6_range')]
        profile['inbounds'][0].update(network['tun'], **self.platforms[platform]['tun'],
                                      route_address=network['home_cidrs'] + fakeip)
        route = profile['route']
        route['rules'][-1]['ip_cidr'] = network['home_cidrs']
        rule_sets = {
            'company-domains': ('domain_suffix', settings['company_domains']),
            'home-domains': ('domain_suffix', settings['home_domains']),
            'home-wifi': ('wifi_ssid', settings['home_ssids']),
        }
        for target in (dns, route):
            target['rules'] = [rule for rule in target['rules']
                               if not rule.get('rule_set') or rule_sets[rule['rule_set']][1]]
        for tag, (field, entries) in rule_sets.items():
            if entries:
                route['rule_set'].append({'tag': tag, 'rules': [{field: entries}]})
        route['rules'][2:2] = self.platforms[platform]['route_rules']
        mac = settings['mac_ssh']
        outbound = profile['outbounds'][1]
        outbound.update(server=mac['server'], server_port=mac['port'], user=mac['user'],
                        password=mac['password'])
        for field in ('host_key', 'host_key_algorithms'):
            values = [mac[field]] if field == 'host_key' else mac[field]
            outbound[field] = values[0] if len(values) == 1 else values
        return profile

    def checked(self, settings, platform, wireguard):
        body = encoded(self.document(settings, platform, wireguard))
        try:
            subprocess.run([self.binary, 'check', '-c', '/dev/stdin'],
                           input=body, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=8, check=True)
        except subprocess.CalledProcessError as exc:
            raise Failure(422, 'sing-box rejected a profile. Check the Mac SSH and routing settings.') from exc
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Failure(503, 'The profile validator is unavailable') from exc
        return body
