"""Two replicated Aquarium documents on the existing signed smart-device RPC."""
import asyncio
import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import time
from uuid import uuid4

from cryptography.fernet import Fernet

from config_journal import Failure, Journal, encoded
from protocol import NODES, pack, unpack

ZONE = timezone(timedelta(hours=7))
METRICS = ('temp', 'ph', 'tds', 'gh', 'kh', 'nh3', 'no2', 'no3', 'po4')
DAYS = (1, 7, 30, 90, 365)
MAX_DOCUMENT = 2 * 1024 * 1024
DOCUMENTS = {'aquarium/feeder': {'feeds': [], 'updated_at': None}, 'aquarium/water': []}
ID = re.compile('[a-f0-9]{32}')
FEED_FIELDS = {'id', 'time', 'portions', 'note', 'enabled'}


def pack_document(message, key):
    # The existing signed envelope stays small. It authenticates the document
    # attachment by digest, allowing years of tests beyond the 64 KiB RPC limit.
    data = encoded(message['value'])
    header = {**message, 'value': hashlib.sha256(data).hexdigest()}
    return pack(header, key) + b'\n' + data


def unpack_document(raw, key):
    header, sep, data = raw.partition(b'\n')
    message = unpack(header, key)
    if not sep:
        return message
    if len(data) > MAX_DOCUMENT + 8192 or hashlib.sha256(data).hexdigest() != message['value']:
        raise ValueError('Invalid aquarium document attachment')
    return {**message, 'value': json.loads(data)}


def note(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f'Note must be at most {limit} characters.')
    return value


def feeds(value):
    if not isinstance(value, list) or len(value) > 12:
        raise ValueError('Enter at most 12 feeds.')
    times, ids, result = set(), set(), []
    for feed in value:
        if not isinstance(feed, dict) or set(feed) - FEED_FIELDS:
            raise ValueError('Invalid feed.')
        at, portions, enabled = (feed.get(field) for field in ('time', 'portions', 'enabled'))
        ident = feed.get('id', uuid4().hex)
        if not isinstance(ident, str) or not ID.fullmatch(ident) or ident in ids:
            raise ValueError('Invalid or duplicate feed ID.')
        if not isinstance(at, str) or not re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', at) or at in times:
            raise ValueError('Feed times must be unique and use 24-hour HH:MM.')
        if type(portions) is not int or portions not in range(1, 10) or type(enabled) is not bool:
            raise ValueError('Enter 1–9 portions and set whether the feed is enabled.')
        times.add(at)
        ids.add(ident)
        result.append(dict(id=ident, time=at, portions=portions, enabled=enabled, note=note(feed.get('note', ''), 80)))
    return sorted(result, key=lambda feed: feed['time'])


def water_test(value):
    if not isinstance(value, dict) or set(value) - {'date', 'note', *METRICS}:
        raise ValueError('Invalid water test.')
    day = value.get('date')
    if not isinstance(day, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', day):
        raise ValueError('Enter a valid test date.')
    try:
        date.fromisoformat(day)
    except ValueError:
        raise ValueError('Enter a valid test date.') from None
    result = dict(date=day, note=note(value.get('note', ''), 200))
    for metric in METRICS:
        number = value.get(metric)
        low, high = {'temp': (10, 40), 'ph': (4, 10)}.get(metric, (0, math.inf))
        if number is not None and (type(number) not in (int, float) or
                                   not low <= number <= high or not math.isfinite(number)):
            raise ValueError(f'Enter a valid {metric} measurement.')
        result[metric] = number
    return result


class AquariumLog:
    def __init__(self, root, config, transport):
        self.node = config['node']
        self.transport = transport
        key = config['key'].encode()
        cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(b'aquarium-journal\0' + key).digest()))
        self.journals = {
            name: Journal(Path(root) / (name.replace('/', '-') + '.bin'), cipher, self.node, NODES,
                          hmac.digest(key, name.encode(), 'sha256'))
            for name in DOCUMENTS
        }
        for name, journal in self.journals.items():
            journal.initialize(DOCUMENTS[name])
        self.mutations = asyncio.Lock()

    def rpc(self, name, action, request, sender):
        journal = self.journals[name]
        if action == 'revision':
            return journal.status()
        if action == 'head':
            head = journal.status(True)
            head.pop('accepted')
            return head
        revision = request['revision']
        if type(revision) is not int or revision < 1:
            raise ValueError('Invalid aquarium revision')
        if action == 'commit':
            journal.commit(revision, request['value'], request['certificate'])
            return {'revision': revision}
        ballot = request['ballot']
        if (not isinstance(ballot, list) or len(ballot) != 2 or type(ballot[0]) is not int
                or ballot[0] <= 0 or ballot[1] != sender):
            raise ValueError('Invalid aquarium ballot')
        if action == 'promise':
            result = journal.promise(revision, ballot)
            if 'head' in result:
                result['head'].pop('accepted')
            return result
        if action == 'accept':
            return journal.accept(revision, ballot, request['value'])
        raise ValueError('Unknown aquarium journal operation')

    async def peers(self, name, action, request=None):
        async def call(node):
            try:
                async with asyncio.timeout(.65):
                    if node == self.node:
                        return await asyncio.to_thread(self.rpc, name, action, request, self.node)
                    return await self.transport.call_aquarium(node, name, action, request)
            except (OSError, ValueError, TimeoutError, Failure):
                return None

        return [result for result in await asyncio.gather(*(call(node) for node in NODES)) if result is not None]

    def adopt(self, name, head):
        if head['revision'] > 0:
            self.journals[name].commit(head['revision'], head['value'], head['certificate'])

    async def refresh(self, name):
        journal = self.journals[name]
        revisions = await self.peers(name, 'revision')
        current = await asyncio.to_thread(journal.status)
        if any(peer['revision'] > current['revision'] for peer in revisions):
            heads = await self.peers(name, 'head')
            if heads:
                await asyncio.to_thread(self.adopt, name, max(heads, key=lambda head: head['revision']))

    async def repair(self, stop):
        while not stop.is_set():
            for name in self.journals:
                try:
                    await self.refresh(name)
                except (OSError, Failure):
                    pass
            try:
                await asyncio.wait_for(stop.wait(), 15)
            except TimeoutError:
                pass

    async def propose(self, name, mutate):
        async with self.mutations:
            journal = self.journals[name]
            for _ in range(3):
                revisions = await self.peers(name, 'revision')
                if len(revisions) < 2:
                    break
                current = await asyncio.to_thread(journal.status, True)
                if any(peer['revision'] > current['revision'] for peer in revisions):
                    heads = await self.peers(name, 'head')
                    if not heads:
                        break
                    await asyncio.to_thread(self.adopt, name, max(heads, key=lambda head: head['revision']))
                    continue
                revision = current['revision'] + 1
                ballot = [max(time.time_ns(), 1 + max(peer['promised'][0] for peer in revisions)), self.node]
                position = dict(revision=revision, ballot=ballot)
                replies = await self.peers(name, 'promise', position)
                votes = [reply for reply in replies if 'accepted' in reply]
                if len(votes) < 2:
                    continue
                accepted = [vote['accepted'] for vote in votes if vote['accepted']]
                if accepted:
                    value = max(accepted, key=lambda vote: vote['ballot'])['value']
                else:
                    value = mutate(current['value'])
                    if len(encoded(value)) > MAX_DOCUMENT:
                        raise ValueError('Aquarium log storage is full.')
                certificate = await self.peers(name, 'accept', dict(position, value=value))
                if len(certificate) < 2:
                    continue
                committed = await self.peers(name, 'commit', dict(revision=revision, value=value, certificate=certificate))
                await asyncio.to_thread(journal.commit, revision, value, certificate)
                if len(committed) < 2:
                    break
                if not accepted:
                    return len(committed)
        raise Failure(503, 'Aquarium needs two nodes to save.')

    async def handle(self, request):
        command = request['command']
        now = datetime.now(ZONE)
        stamp = now.isoformat(timespec='seconds')
        name = 'aquarium/feeder' if command.startswith('feeder ') else 'aquarium/water'
        journal = self.journals[name]
        if command in ('feeder get', 'water list'):
            # A successful writer can finish while this replica is offline.
            # Consult its peers before returning a stale checkpoint.
            await self.refresh(name)
        if command == 'feeder get':
            return {'state': 'ok', 'data': (await asyncio.to_thread(journal.status, True))['value']}
        if command == 'water list':
            days = request.get('days')
            if days is not None and (type(days) is not int or days not in DAYS):
                raise ValueError('Invalid water history range.')
            current = await asyncio.to_thread(journal.status, True)
            rows = sorted(current['value'],
                          key=lambda row: (row['date'], row['updated_at']), reverse=True)
            if days is None:  # Today card uses the two most recent completed tests.
                rows = [row for row in rows if row['date'] <= now.date().isoformat()][:2]
            else:
                start = (now.date() - timedelta(days=days - 1)).isoformat()
                rows = [row for row in rows if start <= row['date'] <= now.date().isoformat()]
            return {'state': 'ok', 'data': rows}
        if command == 'feeder put':
            value = dict(feeds=feeds(request.get('feeds')), updated_at=stamp)
            replicas = await self.propose(name, lambda _: value)
            return {'state': 'ok', 'data': value, 'replicas': replicas}
        if command not in ('water add', 'water update', 'water delete'):
            raise ValueError('Unknown aquarium command.')
        ident = uuid4().hex if command == 'water add' else request.get('id')
        if not isinstance(ident, str) or not ID.fullmatch(ident):
            raise ValueError('Invalid water test ID.')
        row = (dict(water_test(request.get('test')), id=ident, updated_at=stamp)
               if command != 'water delete' else None)

        def mutate(rows):
            if command == 'water add':
                return [*rows, row]
            if not any(test['id'] == ident for test in rows):
                raise Failure(404, 'Water test not found.')
            return [row if test['id'] == ident else test for test in rows
                    if test['id'] != ident or row is not None]

        replicas = await self.propose(name, mutate)
        return {'state': 'ok', 'data': row, 'replicas': replicas}
