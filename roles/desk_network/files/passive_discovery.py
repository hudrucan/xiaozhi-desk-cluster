"""Bounded LAN observations, targeted confirmation, and native ARPSCAN promotion."""
import hashlib
import json
import math
import os
import pathlib
import re
import select
import socket
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from arp import GATEWAY, INTERFACE, LAN, validate_rows
from discovery import changes
from mdns import DATABASE, lan_ip, save_json, write_plugin_results
from scan_protocol import MAX_BYTES, NODES

STALE = 480
GRACE = 600
PROBE_INTERVAL = 30
MAX_AGE = 600
MANAGEMENT = {'192.168.1.101', '192.168.1.102', '192.168.1.103'}
VIPS = {'192.168.1.186', '192.168.1.250'}
MAC = re.compile(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}')
NAME = re.compile(r'[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{0,61}[a-zA-Z0-9])?')
SOCKET = '/run/desk-network-scan/dispatch.sock'
NATIVE_SHA256 = '6861727252aef2c44aeff6ba71c020417283d1360f478995b852068312b95ca4'


def valid_mac(mac):
    return isinstance(mac, str) and MAC.fullmatch(mac) and mac != '00:00:00:00:00:00' and not int(mac[:2], 16) & 1


def valid_sighting(value, node, now):
    if not isinstance(value, dict) or set(value) != {'mac', 'ip', 'hostname', 'source', 'node', 'at'}:
        return False
    addr, name, source, at = (value[k] for k in ('ip', 'hostname', 'source', 'at'))
    return (
        node in NODES and value['node'] == node and valid_mac(value['mac'])
        and type(at) in (int, float) and math.isfinite(at) and -3 <= now - at <= MAX_AGE
        and source in ('arp', 'dhcp')
        and (addr is None or isinstance(addr, str) and lan_ip(addr) == addr and addr not in MANAGEMENT | VIPS)
        and (name is None or isinstance(name, str) and NAME.fullmatch(name))
        and (source == 'dhcp' or name is None)
        and (addr is not None or source == 'dhcp' and name is not None)
    )


def capture_macs():
    path = pathlib.Path('/etc/xiaozhi-peer-arp.json')
    with path.open('rb') as stream:
        config = json.loads(stream.read(16385))
    peers = config['peers']
    own = pathlib.Path('/sys/class/net/wlan0/address').read_text().strip().lower()
    if config['interface'] != INTERFACE or len(peers) != 2 or {p['ip'] for p in peers} | {config['local_ip']} != MANAGEMENT:
        raise ValueError('Unexpected passive capture interface')
    macs = [own, *(p['mac'].lower() for p in peers)]
    if len(set(macs)) != 3 or not all(valid_mac(mac) for mac in macs):
        raise ValueError('Unexpected passive capture MACs')
    return macs


def probe(targets):
    """Verify one bounded batch with unicast first, broadcast only to missed IPs."""
    from mdns import interface_address
    address = interface_address()
    if address not in MANAGEMENT:
        raise ValueError('Unexpected LAN interface')
    own = bytes.fromhex(pathlib.Path('/sys/class/net/wlan0/address').read_text().strip().replace(':', ''))
    local = socket.inet_aton(address)
    broadcast = b'\xff' * 6
    wire = {socket.inet_aton(ip): bytes.fromhex(mac.replace(':', '')) for ip, mac in targets.items() if ip != address}
    control = socket.inet_aton(GATEWAY)
    hits = {}
    reachable = False
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0806)) as arp:
        arp.bind((INTERFACE, 0x0806))
        arp.setblocking(False)

        def send(dest, target):
            hardware = b'\0' * 6 if dest == broadcast else dest
            frame = dest + own + b'\x08\x06\x00\x01\x08\x00\x06\x04\x00\x01' + own + local + hardware + target
            if arp.send(frame.ljust(60, b'\0')) != 60:
                raise OSError('Partial ARP request')

        def collect(seconds):
            nonlocal reachable
            deadline = time.monotonic() + seconds
            while (left := deadline - time.monotonic()) > 0 and select.select([arp], [], [], left)[0]:
                raw = arp.recv(128)
                if (len(raw) < 42 or raw[:6] != own or raw[12:22] != b'\x08\x06\x00\x01\x08\x00\x06\x04\x00\x02'
                    or raw[6:12] != raw[22:28] or raw[32:42] != own + local):
                    continue
                sender, mac = raw[28:32], raw[22:28]
                if not valid_mac(mac.hex(':')):
                    continue
                if sender == control:
                    reachable = True
                if wire.get(sender) == mac:
                    hits[socket.inet_ntoa(sender)] = mac.hex(':')

        send(broadcast, control)
        pairs = list(wire.items())
        for fallback in (False, True):
            for start in range(0, len(pairs), 24):
                for target, expected in pairs[start:start + 24]:
                    if socket.inet_ntoa(target) not in hits:
                        send(broadcast if fallback else expected, target)
                collect(.09)
            # Match the full scanner's 500 ms receive window on broadcast,
            # including clients whose Wi-Fi power saving delays a response.
            collect(.5 if fallback else .22)
    if not reachable:
        raise OSError('Gateway absent; targeted scan inconclusive')
    if targets.get(address) == own.hex(':'):
        hits[address] = own.hex(':')
    return hits, {'received': len(hits)}


class Sightings:
    """Latest address and hostname evidence per MAC, bounded across all listeners."""
    def __init__(self):
        self.entries = {}
        self.serial = 0
        self.epoch = os.urandom(8).hex()

    def add(self, value):
        mac = value['mac']
        record = self.entries.get(mac, {})
        self.serial += 1
        for kind, field in (('address', 'ip'), ('name', 'hostname')):
            if value[field] is not None and (kind not in record or record[kind][1]['at'] < value['at']):
                record[kind] = (self.serial, value)
        if mac in self.entries:
            del self.entries[mac]
        elif len(self.entries) >= 512:
            del self.entries[next(iter(self.entries))]
        self.entries[mac] = record

    def page(self, epoch, cursor, now):
        if epoch != self.epoch:
            cursor = 0
        records = sorted(
            (serial, row) for values in self.entries.values() for serial, row in values.values()
            if serial > cursor and valid_sighting(row, row['node'], now)
        )
        # An ARP+DHCP row may occupy both slots; send it only once.
        page = list(dict(records).items())[:128]
        return {'state': 'ready', 'epoch': self.epoch,
                'cursor': page[-1][0] if page else self.serial,
                'sightings': [row for _, row in page]}


class Presence:
    """Owner-local observations. An inconclusive probe never asserts absence."""
    def __init__(self):
        self.rows = {}
        self.addresses = {}
        self.names = {}
        self.misses = {}

    def forget(self, mac):
        ip = self.rows.pop(mac)[0]
        self.addresses.pop(ip)
        self.misses.pop(mac, None)

    def hit(self, mac, ip, vendor, at):
        old = self.rows.get(mac)
        occupant = self.addresses.get(ip)
        if old and old[2] > at or occupant and self.rows[occupant][2] > at:
            return
        if occupant and occupant != mac:
            self.forget(occupant)
        if old:
            self.addresses.pop(old[0])
        self.rows[mac] = (ip, vendor or (old[1] if old else ''), at)
        self.addresses[ip] = mac
        self.misses.pop(mac, None)

    def observe(self, value, now):
        if not isinstance(value, dict) or not valid_sighting(value, value.get('node'), now):
            return
        mac, ip, name, at = (value[k] for k in ('mac', 'ip', 'hostname', 'at'))
        if name and (mac not in self.names or at >= self.names[mac][1]):
            if len(self.names) >= 512 and mac not in self.names:
                del self.names[min(self.names, key=lambda key: self.names[key][1])]
            self.names[mac] = (name, at)
        if ip and (mac not in self.rows or min(at, now) > self.rows[mac][2]):
            self.hit(mac, ip, '', min(at, now))

    def targets(self, now):
        return {ip: mac for mac, (ip, _, at) in self.rows.items() if now - at >= STALE}

    def confirm(self, targets, hits, started, finished):
        for ip, mac in targets.items():
            row = self.rows.get(mac)
            if not row or row[0] != ip or row[2] > started:
                continue
            if hits.get(ip) == mac:
                self.hit(mac, ip, '', finished)
            else:
                count, previous = self.misses.get(mac, (0, 0))
                if finished - previous > 120:
                    count = 0
                self.misses[mac] = (count + 1, finished)
                if count >= 1 and finished - row[2] >= GRACE:
                    self.forget(mac)

    def projection(self):
        return tuple(sorted((mac, ip, self.names.get(mac, ('', 0))[0], vendor)
                            for mac, (ip, vendor, _) in self.rows.items()))


def local_request(request, timeout):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect(SOCKET)
        from scan_protocol import encoded
        client.sendall(encoded(request) + b'\n')
        with client.makefile('rb') as stream:
            raw = stream.readline(MAX_BYTES + 1)
    if not raw.endswith(b'\n') or len(raw) > MAX_BYTES:
        raise OSError('Invalid scan transport response')
    value = json.loads(raw)
    if value.get('state') != 'ready':
        raise OSError(str(value.get('reason', 'transport_unavailable')))
    return value


class Discovery:
    """Runs only in the fenced native child; all database mutations are native."""
    def __init__(self, permitted, import_enabled=lambda: True):
        self.permitted = permitted
        self.import_enabled = import_enabled
        self.presence = Presence()
        self.applied = None
        self.cursor = 0
        self.epoch = ''
        self.next_probe = 0.
        self.full_requested = False
        self.job = None
        self.full_started = None
        self.full_stats = None
        self.executor = None

    def full(self):
        if self.full_started is None and not (self.job and self.job[0] == 'arp'):
            self.full_requested = True

    def seed(self, db, now):
        # Certified device presence survives a warm handoff. Give seeded rows
        # one targeted confirmation window rather than trusting stale history.
        rows = db.sql.execute(
            'SELECT devMac, devLastIP, devVendor, devName FROM Devices WHERE devPresentLastScan = 1 ORDER BY devMac LIMIT 4096'
        ).fetchall()
        for mac, ip, vendor, name in rows:
            mac = mac.lower() if isinstance(mac, str) else mac
            if valid_mac(mac) and isinstance(ip, str) and lan_ip(ip) == ip and ip not in VIPS:
                vendor = vendor if isinstance(vendor, str) and re.fullmatch(r'[ -~]{1,96}', vendor) and '|' not in vendor else ''
                if isinstance(name, str) and NAME.fullmatch(name):
                    self.presence.names[mac] = (name, 0)
                self.presence.hit(mac, ip, vendor, now - STALE)
        self.applied = self.presence.projection()

    def advance(self, db):
        if not self.permitted():
            return False
        now = time.time()
        if self.applied is None:
            self.seed(db, now)
        try:
            page = local_request({'sightings': self.epoch, 'cursor': self.cursor}, .25)
            for value in page['sightings']:
                self.presence.observe(value, now)
            self.epoch, self.cursor = page['epoch'], page['cursor']
        except (OSError, ValueError, KeyError, TypeError):
            pass
        if self.job and self.job[3].done():
            plugin, targets, started, future = self.job
            self.job = None
            try:
                found = future.result()
                if plugin == 'arp':
                    rows = {ip: row for ip, row in validate_rows(found['found']).items() if ip not in VIPS}
                    for ip, (mac, vendor) in rows.items():
                        self.presence.hit(mac, ip, vendor, started)
                    self.full_stats = dict(found['stats'], state='ready', **changes(DATABASE, rows))
                else:
                    self.presence.confirm(targets, found['found'], started, now)
            except (OSError, ValueError, KeyError, TypeError) as error:
                if plugin == 'arp':
                    self.full_stats = {'state': 'unavailable', 'reason': str(error)}
        changed = self.import_enabled() and self.presence.projection() != self.applied
        if not changed:
            self.report_full(False)
        return changed

    def start_job(self, now, allow_probe=True):
        if self.job or not self.permitted():
            return
        if self.full_requested:
            self.full_requested = False
            self.full_started = now
            plugin, targets, timeout = 'arp', {}, 45
        elif allow_probe and now >= self.next_probe:
            self.next_probe = now + PROBE_INTERVAL
            targets = self.presence.targets(now)
            if not targets:
                return
            plugin, timeout = 'probe', 15
        else:
            return
        if self.executor is None:
            self.executor = ThreadPoolExecutor(max_workers=1)
        future = self.executor.submit(local_request, {'plugin': plugin, 'targets': targets}, timeout)
        self.job = (plugin, targets, now, future)

    def promote(self, db, plugins, native_plugin, native_state, log_path):
        if not self.permitted() or not self.import_enabled():
            return
        rows = self.presence.projection()
        changed = rows != self.applied
        if changed or native_state().processScan is True:
            plugin = next((item for item in plugins if item['unique_prefix'] == 'ARPSCAN'), None)
            if plugin is None:
                return
            native = dict(plugin)
            native['database_column_definitions'] = [*plugin['database_column_definitions'],
                {'column': 'helpVal1', 'mapped_to_column': 'scanName', 'type': 'label'}]
            at = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            params = [
                (0, 'ARPSCAN', mac, ip, 'null', at, ip, vendor, LAN + ' --interface=' + INTERFACE,
                 'null', 'not-processed', '', 'null', 'ARPSCAN', 'null', name, '', '', '')
                for mac, ip, name, vendor in rows
            ]
            native_plugin.process_plugin_events(db, native, params)
            if not params and changed:
                native_state('Process scan: True', None, None, None, None, True)
            if changed:
                # Last result is diagnostic; ingestion above does not replay files.
                pending = None
                try:
                    with tempfile.NamedTemporaryFile(dir=log_path.parent, prefix='.desk-arp-result-', delete=False) as temp:
                        pending = pathlib.Path(temp.name)
                    write_plugin_results(pending, [(mac, ip, ip, vendor, LAN + ' --interface=' + INTERFACE, '', 'ARPSCAN', '') for mac, ip, _, vendor in rows])
                    os.replace(pending, log_path)
                except OSError:
                    pass
                finally:
                    if pending is not None:
                        try:
                            pending.unlink(missing_ok=True)
                        except OSError:
                            pass
            self.applied = rows
        self.report_full(changed)

    def report_full(self, changed):
        if self.full_stats is not None:
            try:
                save_json(pathlib.Path('/tmp/desk-arp-status.json'),
                          dict(self.full_stats, started_at=self.full_started, finished_at=time.time(),
                               unchanged=not changed, devices=len(self.presence.rows)))
            except OSError:
                pass
            self.full_started = self.full_stats = None


def install(native, permitted):
    """Run the verified native scan pipeline on its existing five-second loop."""
    import plugin
    from const import logPath

    path = pathlib.Path(native.__file__)
    source = path.read_bytes()
    if hashlib.sha256(source).hexdigest() != NATIVE_SHA256:
        raise RuntimeError('Passive discovery requires the verified NetAlertX main loop')
    engine = Discovery(permitted, lambda: native.get_setting_value('ARPSCAN_IMPORT_ON', default=True))
    execute = plugin.execute_plugin

    def execute_plugin(db, all_plugins, definition):
        if definition['unique_prefix'] == 'ARPSCAN':
            engine.full()
            return
        return execute(db, all_plugins, definition)

    def promote(db, plugins):
        engine.promote(db, plugins, plugin, native.updateState, pathlib.Path(logPath) / 'plugins/last_result.ARPSCAN.log')

    source = source.decode().replace(
        '            if conf.last_scan_run + datetime.timedelta(minutes=1) < conf.loop_start_time:\n'
        '                # last time any scan or maintenance/upkeep was run\n'
        '                conf.last_scan_run = loop_start_time',
        '            desk_due = conf.last_scan_run + datetime.timedelta(minutes=1) < conf.loop_start_time\n'
        '            desk_changed = desk_discovery.advance(db)\n'
        '            if desk_due or desk_changed:\n'
        '                if desk_due:\n'
        '                    conf.last_scan_run = loop_start_time',
    ).replace(
        '                    pm.run_plugin_scripts("schedule")',
        '                    if desk_due:\n'
        '                        pm.run_plugin_scripts("schedule")',
    ).replace(
        '                    pm.run_plugin_scripts("always_after_scan")',
        '                    if desk_due or desk_changed:\n'
        '                        pm.run_plugin_scripts("always_after_scan")\n'
        '                    desk_promote(db, all_plugins)',
    ).replace(
        '        # WORKFLOWS handling',
        '        desk_discovery.start_job(time.time(), allow_probe=not (pause_until_dt and is_datetime_future(pause_until_dt)))\n\n'
        '        # WORKFLOWS handling',
    )
    # Inherit the actual native module dictionary. Do not import again or create
    # databases or threads in the preloader.
    from types import CodeType, FunctionType
    code = compile(source, str(path), 'exec')
    main = next(item for item in code.co_consts if isinstance(item, CodeType) and item.co_name == 'main')
    native.__dict__.update(desk_discovery=engine, desk_promote=promote)
    plugin.execute_plugin = execute_plugin
    return FunctionType(main, native.__dict__, 'main', native.main.__defaults__)
