"""Certified Xiaozhi power intent and a fixed systemd execution boundary."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import hmac
from http.client import HTTPConnection, HTTPException
import json
from pathlib import Path
import subprocess
import threading
import time

from config_journal import Failure as JournalFailure, Journal, atomic, encoded

UNITS = ('xiaozhi-worker', 'xiaozhi-core', 'xiaozhi-mqtt-gateway', 'xiaozhi-runtime-apply')
PATH = '/api/cluster/operations/xiaozhi-power'
PEER = '/peer/xiaozhi-power/'
RUNTIME = Path('/run/desk-node-maintenance')
SEED = {'xiaozhi_power': 'on'}
RUNTIME_TRANSACTION = Path('/var/lib/xiaozhi-runtime-apply/journal.json')
READBACK_SECONDS = 15
STATUS_TTL = 2
TRANSITIONAL = frozenset(('activating', 'deactivating'))


class PublicData:
    """Journal payload contains only on/off and signed consensus receipts."""
    encrypt = decrypt = staticmethod(bytes)


def same_origin(headers, public_host):
    origins = headers.get_all('Origin', [])
    sites = headers.get_all('Sec-Fetch-Site', [])
    forwarded = headers.get_all('X-Forwarded-Proto', [])
    if sites not in ([], ['same-origin']):
        return False
    if headers.get_all('Host') == [public_host]:
        return origins == ['http://' + public_host] and not forwarded
    return (headers.get_all('Host') == ['cluster.huynm.dev']
            and origins == ['https://cluster.huynm.dev'] and forwarded == ['https'])


class Power:
    def __init__(self, control, runtime=RUNTIME, run=None):
        self.control = control
        self.node = control.node
        self.failure = control.failure
        self.run = run or subprocess.run
        self.admission = runtime / 'xiaozhi-power-on'
        self.paused = runtime / 'xiaozhi-power-paused'
        self.runtime = runtime
        key = hmac.digest(control.key, b'xiaozhi-power-v1', 'sha256')
        self.journal = Journal(control.path.with_name('xiaozhi-power.json'), PublicData(),
                               self.node, control.members, key)
        self.journal.initialize(SEED)
        self.mutation = threading.Lock()
        self.execution = threading.Lock()
        self.status_refresh = threading.Lock()
        self.status_lock = threading.Lock()
        self.status_generation = 0
        self.cached_status = None
        self.applied = None
        self.wake = threading.Event()

    def systemctl(self, verb, *options, check=True):
        return self.run(['/usr/bin/systemctl', verb, *options, *UNITS],
                        capture_output=True, text=True, timeout=5, check=check)

    def inspect(self):
        try:
            reply = self.systemctl('is-active', check=False)
            states = reply.stdout.splitlines()
            if len(states) == len(UNITS) and reply.returncode in (0, 3):
                return dict(zip(UNITS, states))
        except (OSError, subprocess.SubprocessError):
            pass
        return dict.fromkeys(UNITS, 'unknown')

    def runtime_idle(self):
        try:
            state = json.loads(RUNTIME_TRANSACTION.read_bytes())
        except FileNotFoundError:
            return True
        except (OSError, ValueError):
            return False
        return isinstance(state, dict) and state.get('state') in ('complete', 'rolled_back')

    def apply(self, head):
        if not self.execution.acquire(blocking=False):
            return self.peer('units', {})
        self.invalidate_status()
        try:
            revision, desired = head['revision'], head['value']['xiaozhi_power']
            current = self.journal.status(True)
            states = self.inspect()
            expected = 'active' if desired == 'on' else 'inactive'
            if current['revision'] != revision or current['accepted']:
                return {'revision': current['revision'], 'units': states, 'applied': False}
            try:
                if desired == 'off':
                    self.admission.unlink(missing_ok=True)
                    if any(state != 'inactive' for state in states.values()):
                        self.paused.unlink(missing_ok=True)
                    if not self.runtime_idle():
                        return {'revision': revision, 'units': states, 'applied': False}
                    if any(state != 'inactive' for state in states.values()):
                        if set(states.values()) <= {'inactive', 'deactivating'}:
                            return {'revision': revision, 'units': states, 'applied': False}
                        self.systemctl('stop')
                        states = self.inspect()
                        if any(state != 'inactive' for state in states.values()):
                            return {'revision': revision, 'units': states, 'applied': False}
                    if self.applied != revision:
                        self.systemctl('mask', '--runtime')
                elif self.applied != revision or not self.admission.exists():
                    if revision != 0:
                        self.systemctl('unmask', '--runtime')
                    with self.journal.lock:
                        current = self.journal.status(True)
                        if current['revision'] != revision or current['accepted']:
                            return {'revision': current['revision'], 'units': states, 'applied': False}
                        self.admission.touch()
                    if set(states.values()) - {'active', 'activating'}:
                        self.systemctl('start')
                states = self.inspect()
                ok = all(state == expected for state in states.values())
                with self.journal.lock:
                    latest = self.journal.status(True)
                    ok = ok and latest['revision'] == revision and not latest['accepted']
                    if ok:
                        self.applied = revision
                    if desired == 'off' and ok:
                        if not self.paused.exists():
                            self.paused.touch()
                    else:
                        self.paused.unlink(missing_ok=True)
            except (OSError, subprocess.SubprocessError):
                self.paused.unlink(missing_ok=True)
                states, ok = self.inspect(), False
            self.control.cached_health = (0, None)
            return {'revision': revision, 'units': states, 'applied': ok}
        finally:
            self.invalidate_status()
            self.execution.release()

    def peer(self, action, value):
        if action == 'head' and value == {}:
            with self.control.lock:
                maintenance_idle = self.control.active() is None and not self.control.state['maintenance']
            return {**self.journal.status(True), 'runtime_idle': self.runtime_idle(),
                    'maintenance_idle': maintenance_idle}
        if action == 'units' and value == {}:
            head = self.journal.status()
            return {'revision': head['revision'], 'units': self.inspect(),
                    'applied': self.applied == head['revision']}
        if action == 'apply' and set(value) == {'revision'}:
            head = self.journal.status(True)
            if type(value['revision']) is int and value['revision'] == head['revision'] and head['revision'] > 0:
                result = self.apply(head)
                if not result['applied']:
                    self.wake.set()
                return result
        fields = {'promise': {'revision', 'ballot'}, 'accept': {'revision', 'ballot', 'value'},
                  'commit': {'revision', 'value', 'certificate'}}
        if action not in fields or set(value) != fields[action]:
            raise self.failure(400, 'Invalid Xiaozhi power request')
        revision = value['revision']
        if type(revision) is not int or revision <= 0:
            raise self.failure(400, 'Invalid Xiaozhi power revision')
        if action in ('promise', 'accept'):
            ballot = value['ballot']
            if (not isinstance(ballot, list) or len(ballot) != 2 or type(ballot[0]) is not int
                    or ballot[0] <= 0 or ballot[1] not in self.control.members):
                raise self.failure(400, 'Invalid Xiaozhi power ballot')
        if action != 'promise' and value['value'] not in (SEED, {'xiaozhi_power': 'off'}):
            raise self.failure(400, 'Invalid Xiaozhi power value')
        try:
            if action == 'promise':
                return self.journal.promise(revision, ballot)
            if action == 'accept':
                receipt = self.journal.accept(revision, ballot, value['value'])
                self.invalidate_status()
                return receipt
            certificate = value['certificate']
            if not isinstance(certificate, list) or not 2 <= len(certificate) <= 3:
                raise self.failure(400, 'Invalid Xiaozhi power certificate')
            with self.journal.lock:
                before = self.journal.status()['revision']
                self.journal.commit(revision, value['value'], certificate)
                current = self.journal.status()
                if current['revision'] != revision:
                    raise self.failure(409, 'Xiaozhi power revision was superseded')
                if revision != before:
                    self.invalidate_status()
                    # Only an applied, certified revision may expose either marker.
                    self.admission.unlink(missing_ok=True)
                    self.paused.unlink(missing_ok=True)
                    self.wake.set()
            return {'revision': revision}
        except JournalFailure as error:
            raise self.failure(error.code, error.message) from None

    def fanout(self, action, value):
        def call(node):
            try:
                reply = self.control.peer(node, PEER + action, value)
                return node, reply
            except (self.failure, OSError, ValueError):
                return node, None
        with ThreadPoolExecutor(max_workers=3) as pool:
            return {node: reply for node, reply in pool.map(call, self.control.members) if reply is not None}

    def refresh(self):
        heads = self.fanout('head', {})
        head = self.journal.status(True)
        if heads:
            best = max(heads.values(), key=lambda value: value['revision'])
            if best['revision'] > head['revision']:
                self.peer('commit', {k: best[k] for k in ('revision', 'value', 'certificate')})
                head = self.journal.status(True)
        pending = any(h['revision'] == head['revision'] and h['accepted'] for h in heads.values())
        return head, heads, pending

    def choose(self, head, heads, desired):
        revision = head['revision'] + 1
        ballot = [max(time.time_ns(), 1 + max(h['promised'][0] for h in heads.values())), self.node]
        position = {'revision': revision, 'ballot': ballot}
        promises = self.fanout('promise', position)
        votes = [p for p in promises.values() if 'accepted' in p]
        if len(votes) < 2:
            raise self.failure(503, 'Xiaozhi power needs two voters')
        accepted = [v['accepted'] for v in votes if v['accepted']]
        if accepted:
            value = max(accepted, key=lambda vote: vote['ballot'])['value']
        elif desired is not None:
            value = {'xiaozhi_power': desired}
        else:
            return None
        certificate = list(self.fanout('accept', {**position, 'value': value}).values())
        if len(certificate) < 2:
            raise self.failure(503, 'Xiaozhi power did not reach a voting majority')
        commit = {'revision': revision, 'value': value, 'certificate': certificate}
        copies = self.fanout('commit', commit)
        if len(copies) < 2:
            raise self.failure(503, 'Xiaozhi power commit could not be confirmed on two nodes')
        if self.node not in copies:
            self.peer('commit', commit)
        return revision, value['xiaozhi_power']

    def snapshot(self, head, readings, pending=False):
        desired = head['value']['xiaozhi_power']
        expected = 'active' if desired == 'on' else 'inactive'
        nodes = {}
        for node in self.control.members:
            row = readings.get(node, {})
            states = row.get('units', {})
            matches = (row.get('revision') == head['revision'] and row.get('applied') is True
                       and all(states.get(unit) == expected for unit in UNITS))
            nodes[node] = {'units': {unit: states.get(unit, 'unknown') for unit in UNITS},
                           'matches': matches}
        count = sum(row['matches'] for row in nodes.values())
        result = 'done' if count == 3 and not pending else 'partial' if count else 'failed'
        return {'xiaozhi_power': desired, 'revision': head['revision'], 'result': result,
                'state': desired if result == 'done' else 'partial', 'nodes': nodes}

    def invalidate_status(self):
        with self.status_lock:
            self.cached_status = None
            self.status_generation += 1

    def status(self):
        # Coalesce concurrent GETs without making mutations wait on network I/O.
        with self.status_refresh:
            with self.status_lock:
                if self.cached_status and time.monotonic() < self.cached_status[0]:
                    return self.cached_status[1]
                generation = self.status_generation
            with ThreadPoolExecutor(max_workers=1) as pool:
                units = pool.submit(self.fanout, 'units', {})
                head, heads, pending = self.refresh()
                readings = units.result()
            local = readings.get(self.node)
            if local is not None and local['revision'] < head['revision']:
                # Refresh can adopt a newer certificate after the local units read.
                readings[self.node] = self.peer('units', {})
            result = self.snapshot(head, readings, pending or len(heads) < 2)
            with self.status_lock:
                if (self.status_generation == generation
                        and not self.mutation.locked() and not self.execution.locked()):
                    self.cached_status = (time.monotonic() + STATUS_TTL, result)
            return result

    def wait_readback(self, head, readings):
        deadline = time.monotonic() + READBACK_SECONDS
        while True:
            result = self.snapshot(head, readings)
            if result['result'] == 'done':
                return result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {**result, 'result': 'partial'}
            time.sleep(min(1, remaining))
            readings = self.fanout('units', {})

    def prepare(self):
        head, heads, _ = self.refresh()
        if len(heads) < 2:
            raise self.failure(503, 'Xiaozhi power needs two voters')
        payload = {'action': 'xiaozhi-off', 'revision': head['revision'],
                   'expires': int(time.time()) + 60}
        return {**payload, 'token': self.control.sign_token(payload)}

    def set(self, body):
        off = set(body) == {'xiaozhi_power', 'token', 'confirm'} and body['xiaozhi_power'] == 'off'
        on = body == SEED
        if not on and not (off and body['confirm'] == 'OFF'):
            raise self.failure(400, 'Invalid Xiaozhi power request')
        if not self.mutation.acquire(blocking=False):
            raise self.failure(409, 'Another Xiaozhi power operation is in progress')
        self.invalidate_status()
        try:
            head, heads, pending = self.refresh()
            if off:
                token = self.control.decode_token(body['token'])
                if (set(token) != {'action', 'revision', 'expires'} or token['action'] != 'xiaozhi-off'
                        or token['revision'] != head['revision'] or type(token['expires']) is not int
                        or not time.time() < token['expires'] <= time.time() + 60):
                    raise self.failure(409, 'Confirmation expired or state changed; prepare again')
            if len(heads) < 2:
                return self.snapshot(head, {})
            desired = body['xiaozhi_power']
            if any(h.get('maintenance_idle') is not True for h in heads.values()):
                raise self.failure(409, 'Finish node maintenance before changing Xiaozhi power')
            if off and any(h.get('runtime_idle') is not True for h in heads.values()):
                raise self.failure(409, 'Finish the Xiaozhi Settings transaction before turning Xiaozhi off')
            changed = False
            if pending or desired != head['value']['xiaozhi_power']:
                chosen = self.choose(head, heads, desired)
                if chosen[1] != desired:
                    raise self.failure(409, 'A previous power change was recovered; check status before confirming again')
                changed = chosen[1] != head['value']['xiaozhi_power']
                head = self.journal.status(True)
            readings = self.fanout('apply', {'revision': head['revision']}) if head['revision'] else self.fanout('units', {})
            result = self.wait_readback(head, readings)
            if changed:
                self.notify(result)
            return result
        finally:
            self.invalidate_status()
            self.mutation.release()

    def notify(self, result):
        token = self.control.config.get('power_ntfy_token')
        if not token:
            return
        body = ('Xiaozhi ' + result['xiaozhi_power'] + ' · ' + result['result']).encode()
        try:
            with closing(HTTPConnection(self.control.config['public_host'], 2586, timeout=2)) as conn:
                conn.request('POST', '/desk-events', body, {
                    'Authorization': 'Bearer ' + token,
                    'Title': 'Xiaozhi power',
                    'Content-Type': 'text/plain; charset=utf-8',
                })
                with conn.getresponse() as response:
                    if 200 <= response.status < 300:
                        return
        except (OSError, HTTPException):
            pass
        print('Xiaozhi power notification was not delivered', flush=True)

    def reconcile(self):
        head, heads, pending = self.refresh()
        # A rebooted minority must not open the boot gate from a stale On.
        # A known local Off can always close the gate and reapply the pause.
        if pending:
            self.admission.unlink(missing_ok=True)
            if len(heads) >= 2 and self.node == min(heads) and self.mutation.acquire(blocking=False):
                try:
                    self.choose(head, heads, None)
                finally:
                    self.mutation.release()
        elif len(heads) >= 2 or head['value']['xiaozhi_power'] == 'off':
            result = self.apply(head)
            if not result['applied'] and TRANSITIONAL.intersection(result['units'].values()):
                return 1
        return 15

    def monitor(self):
        while True:
            self.wake.clear()
            delay = 15
            try:
                delay = self.reconcile()
            except (self.failure, OSError, ValueError, JournalFailure):
                pass
            self.wake.wait(delay)
