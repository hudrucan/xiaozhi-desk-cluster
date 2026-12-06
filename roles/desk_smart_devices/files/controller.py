"""Intentional minimal copy of camera Controller.reconcile, lines 163–180.

Source: roles/desk_camera/files/controller.py (Task 23b approval).
Retain sticky ownership, majority election/renewal, stamp+10 permit, 15s grants,
17s restart quarantine, 2s owner / 5s standby. Camera-style placement is
provided by Placement; camera reachability and media behavior remain omitted.
Lease and signed protocol remain the unchanged HA helpers. Future extraction
should reconcile both copies together; this module does not import camera.
"""
import asyncio
import hashlib
import secrets
from pathlib import Path
from lease import Lease, clock
from protocol import encoded
from placement import Placement


class Controller:
    def __init__(self, config, declaration, transport, root, monotonic=clock, placement=None):
        self.node, self.members = config['node'], config['members']
        self.device = declaration['id']
        self.area = declaration['area']
        self.enabled = config['eligible_nodes']
        self.clock, self.transport = monotonic, transport
        self.root = Path(root)/self.device
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lease = Lease(self.root/'vote.json', clock=monotonic)
        # All public device definitions must match; tokens never enter this hash/status.
        self.definition = hashlib.sha256(encoded(declaration)).hexdigest()
        self.term = self.generation = None
        self.until = self.heads_at = 0.
        self.heads = {}
        self.stopping = False
        self.worker = None
        self.released_term = None
        self.claim_until = 0.
        self.placement = placement or Placement(config,{self.device:self},monotonic)

    def owned(self):
        return not self.stopping and self.term is not None and self.clock() < self.until

    def eligible(self):
        return not self.stopping and self.node in self.enabled and not (self.root/'drain').exists()

    def status(self, observe=True):
        drain = (self.root/'drain').exists()  # One stat per status, not two.
        return dict(node=self.node, definition=self.definition, lease=self.lease.status(),
                    owned=self.owned(), eligible=not self.stopping and self.node in self.enabled and not drain,
                    score=self.placement.score(),
                    remaining=max(0., self.until-self.clock()) if self.owned() else 0.,
                    generation=self.generation if self.owned() else None,
                    observation=self.worker.status() if self.worker and observe else {},
                    voter_ready=self.clock() >= self.lease.quarantine,
                    draining=self.stopping or drain,
                    claim_blocked=self.clock() < self.claim_until,
                    rebalance=dict(cooling=self.clock() < self.placement.rebalance.cooldown_until))

    def rpc(self, action, value, sender):
        if action == 'fleet_status' and value == {}:
            # Rebalance reads only lease/placement fields; omitting observations keeps
            # this 2 s, all-device fanout from encoding every device's metadata.
            return dict(devices={d:c.status(observe=False) for d,c in self.placement.controllers.items()})
        if action in ('status', 'get'):
            return self.status()  # get is cached: never device IO in the NATS callback.
        if action not in ('lease','release') or value.get('definition') != self.definition or sender not in self.enabled:
            raise ValueError('Lease not admitted')
        term = value.get('term')
        if (not isinstance(term, list) or len(term) != 2 or type(term[0]) is not int
                or not 0 < term[0] < 1000000000 or term[1] != sender):
            raise ValueError('Invalid term')
        if action == 'release':
            # The holder has already revoked its permit and owns the idle driver
            # lane. Never clear another term, nor permit a delayed renewal to
            # re-create this released grant. Persisted promises remain unchanged.
            with self.lease.lock:
                if self.lease.term != term or self.lease.holder != sender:
                    if self.released_term == term:
                        return dict(released=term)
                    raise ValueError('Release is not the current holder')
                self.released_term = list(term)
                self.lease.holder = None
                self.lease.until = self.clock()
                self.placement.rebalance.released()
                if sender == self.node:
                    self.claim_until = self.clock()+self.placement.rebalance.cooldown
                return dict(released=term)
        if self.released_term is not None and term <= self.released_term:
            raise ValueError('Lease term released')
        return self.lease.grant(term, sender)

    async def fanout(self, action, value=None):
        replies = await asyncio.gather(*(self.transport.call(self, n, action, value or {})
                                        for n in self.members), return_exceptions=True)
        return {n:r for n,r in zip(self.members,replies) if isinstance(r,dict)}

    async def reconcile(self):
        stamp = self.clock()
        heads = await self.fanout('status')
        self.heads = heads = {n:h for n,h in heads.items() if h.get('definition') == self.definition}
        self.heads_at = stamp
        if self.owned():
            if not self.eligible():
                self.until = 0
            else:
                stamp = self.clock()
                votes = await self.fanout('lease', dict(term=self.term,definition=self.definition))
                if self.valid_votes(votes,self.term) >= 2 and self.owned():
                    self.until = stamp+10
        if not self.owned():
            self.term = None
            active = any(h['owned'] or h['lease']['holder'] for h in heads.values())
            if not active and len(heads) >= 2:
                async with self.placement.lock:
                    # Another local device may have acquired a slot after fanout.
                    # Re-read our live slot count before admitting another election.
                    heads[self.node] = self.status()
                    choices = sorted((h['score'],self.placement.tie(self.device,n),n)
                                     for n,h in heads.items() if h['eligible'] and not h.get('claim_blocked',False))
                    if choices and choices[0][2] == self.node and self.eligible():
                        term = [max(h['lease']['promised'][0] for h in heads.values())+1,self.node]
                        stamp = self.clock()
                        votes = await self.fanout('lease',dict(term=term,definition=self.definition))
                        if self.valid_votes(votes,term) >= 2 and self.clock() < stamp+10:
                            self.term, self.until, self.generation = term,stamp+10,secrets.token_hex(16)

    async def release_for_rebalance(self):
        worker = self.worker
        if (not self.owned() or not self.eligible() or worker is None or worker.draining
                or not worker.lock.acquire(blocking=False)):
            return False
        try:
            term = list(self.term)
            self.until = 0  # All driver budget checks stop before any voter unlocks.
            self.term = self.generation = None
            self.claim_until = self.clock()+self.placement.rebalance.cooldown
            self.placement.rebalance.released()
            with worker.state_lock:
                worker.observations = {}
            votes = await self.fanout('release',dict(term=term,definition=self.definition))
            # A missing ACK never resurrects the permit. Unreleased grants expire
            # after the original 15s; global cooldown is visible on reached peers.
            return len(votes) == len(self.members) and all(v.get('released') == term for v in votes.values())
        finally:
            worker.lock.release()

    @staticmethod
    def valid_votes(votes, term):
        return sum(v.get('term') == term and v.get('holder') == term[1] and v.get('ttl') == 15
                   for v in votes.values())

    def public(self):
        now = self.clock()
        heads = self.heads.copy()
        owners = [(n,h) for n,h in heads.items() if n != self.node and h.get('owned') and
                  0 <= now-self.heads_at < min(7.,h.get('remaining',0))]
        if self.owned():
            observation = self.worker.status() if self.worker else {}
            if self.owned():
                owners.append((self.node,dict(generation=self.generation, observation=observation)))
        owner,head = owners[0] if len(owners) == 1 else (None,{})
        observation = head.get('observation',{})
        available = bool(owner and observation.get('available'))
        # Peer observation age uses elapsed BOOTTIME since collection, never response time.
        if owner and owner != self.node:
            available = available and now-self.heads_at < min(7,observation.get('fresh_for',0))
        return dict(device=self.device, area=self.area, owner=owner, generation=head.get('generation') if owner else None,
                    available=available, state='available' if available else 'unknown',
                    observed_at=observation.get('observed_at') if available else None,
                    observed_at_by_capability=observation.get('observed_at_by_capability',{}) if available else {},
                    observed=observation.get('observed',{}) if available else {})

    async def run(self, stop):
        try:
            while not stop.is_set():
                try:
                    await self.reconcile()
                except Exception:
                    import logging
                    logging.warning('Smart devices reconciliation deferred; details withheld')
                delay = 2 if self.owned() or self.term is not None else 5
                try:
                    await asyncio.wait_for(stop.wait(),delay)
                except TimeoutError:
                    pass
        finally:
            self.stopping = True
            self.until = 0
