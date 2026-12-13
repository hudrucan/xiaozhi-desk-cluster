"""Private transport for the cluster's existing encrypted configuration journal."""
import hashlib
import hmac
import http.client
import json
import re
import secrets
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from config_journal import Failure, digest, encoded
from phone_profile import validate_settings

LIMIT = 1024 * 1024
PORT = 51856


def signature(key, path, timestamp, nonce, body):
    message = '\n'.join((path, timestamp, nonce, hashlib.sha256(body).hexdigest()))
    return hmac.new(key, message.encode(), hashlib.sha256).hexdigest()


def load_document(raw):
    return json.loads(raw, parse_constant=lambda _: None)


class Replicas:
    def __init__(self, journal, node, members, key, certificate):
        self.journal, self.node, self.members, self.key = journal, node, members, key
        self.lock = threading.RLock()
        self.nonces = {}
        self.nonce_lock = threading.Lock()
        self.pool = ThreadPoolExecutor(max_workers=len(members))
        self.context = ssl.create_default_context(cafile=certificate)

    def authenticate(self, source, path, headers, body):
        timestamp = headers.get('X-Desk-Time', '')
        nonce = headers.get('X-Desk-Nonce', '')
        now = time.time()
        if (source not in self.members.values() or not re.fullmatch('[0-9]{10}', timestamp)
                or abs(now - int(timestamp)) > 15 or not re.fullmatch('[0-9a-f]{32}', nonce)
                or not hmac.compare_digest(headers.get('X-Desk-Signature', ''),
                                           signature(self.key, path, timestamp, nonce, body))):
            raise Failure(403, 'Private cluster endpoint')
        with self.nonce_lock:
            self.nonces = {value: stamp for value, stamp in self.nonces.items() if now - stamp < 35}
            if nonce in self.nonces or len(self.nonces) >= 2048:
                raise Failure(403, 'Private cluster endpoint')
            self.nonces[nonce] = now

    def peer(self, action, value):
        if action == 'status':
            return self.journal.status(True)
        revision = value['revision']
        if action == 'promise':
            return self.journal.promise(revision, value['ballot'])
        if action in ('accept', 'commit'):
            validate_settings(value['value'])
            if action == 'accept':
                return self.journal.accept(revision, value['ballot'], value['value'])
            self.journal.commit(revision, value['value'], value['certificate'])
            return {}
        raise Failure(404, 'Unknown cluster action')

    def call(self, node, action, value):
        if node == self.node:
            return self.peer(action, value)
        path = f'/peer/{action}'
        body = encoded(value)
        timestamp, nonce = str(int(time.time())), secrets.token_hex(16)
        headers = {'X-Desk-Time': timestamp, 'X-Desk-Nonce': nonce,
                   'X-Desk-Signature': signature(self.key, path, timestamp, nonce, body),
                   'Content-Type': 'application/json'}
        connection = http.client.HTTPSConnection(self.members[node], PORT, timeout=2,
                                                  context=self.context,
                                                  source_address=(self.members[self.node], 0))
        try:
            connection.request('POST', path, body, headers)
            response = connection.getresponse()
            if response.status != 200:
                raise Failure(response.status, 'Cluster peer rejected the request')
            raw = response.read(LIMIT + 1)
        finally:
            connection.close()
        if len(raw) > LIMIT:
            raise Failure(502, 'Oversize cluster response')
        return load_document(raw)

    def fanout(self, action, value=None):
        jobs = {node: self.pool.submit(self.call, node, action, value or {}) for node in self.members}
        replies = {}
        for node, job in jobs.items():
            try:
                replies[node] = job.result()
            except (Failure, OSError, ValueError, http.client.HTTPException):
                continue
        return replies

    def refresh(self):
        heads = self.fanout('status')
        if heads:
            head = max(heads.values(), key=lambda item: item['revision'])
            if head['revision'] > self.journal.status()['revision']:
                self.peer('commit', head)
        if len(heads) < 2:
            raise Failure(503, 'Two sing-box nodes are needed to confirm the current profiles')
        return heads

    def round(self, heads, revision, wanted):
        ballot = [max(head['promised'][0] for head in heads.values()) + 1, self.node]
        proposal = {'revision': revision + 1, 'ballot': ballot}
        promises = self.fanout('promise', proposal)
        if len(promises) < 2 or any('head' in promise for promise in promises.values()):
            return False, False
        prior = [promise['accepted'] for promise in promises.values() if promise['accepted']]
        choice = max(prior, key=lambda item: item['ballot'])['value'] if prior else wanted
        # A read recovers interrupted writes but has no new value to propose.
        if choice is None:
            return True, False
        proposal['value'] = choice
        receipts = self.fanout('accept', proposal)
        if len(receipts) < 2:
            return False, False
        commit = {'revision': revision + 1, 'value': choice, 'certificate': list(receipts.values())}
        self.peer('commit', commit)
        self.fanout('commit', commit)
        return True, digest(choice) == digest(wanted)

    def snapshot(self):
        with self.lock:
            for _ in range(3):
                heads = self.refresh()
                head = self.journal.status(True)
                if not any(item['accepted'] and item['revision'] == head['revision']
                           for item in heads.values()):
                    return head['revision'], head['value']
                settled, _ = self.round(heads, head['revision'], None)
                if settled:
                    head = self.journal.status(True)
                    return head['revision'], head['value']
        raise Failure(503, 'A profile update is being recovered. Try again shortly.')

    def save(self, revision, settings):
        with self.lock:
            for _ in range(3):
                heads = self.refresh()
                if revision != self.journal.status()['revision']:
                    break
                settled, chosen = self.round(heads, revision, settings)
                if settled and chosen:
                    return
                if settled:
                    break
        raise Failure(409, 'Settings changed on another node. Reload and try again.')
