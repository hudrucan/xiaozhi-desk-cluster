"""Draft only: injected ownership, driver IO, bounded async signed RPC jobs.

Service polling and explicitly enabled power writes share this nonqueueing lane.
Lease/protocol are imported unchanged from desk_homeassistant, on PYTHONPATH.
"""
import asyncio
import copy
from http.client import HTTPException
import math
import re
import threading
import time
from lease import clock
from protocol import NODES, encoded, pack, unpack

PREFIX = 'desk.ha.smart_devices'


class NotOwner(Exception):
    pass


READBACK_ATTEMPTS = 3
READBACK_DELAY = .15


class Worker:
    def __init__(self, device_id, driver, authority, monotonic=clock, wall=time.time, write_enabled=False):
        self.device_id, self.driver, self.authority = device_id, driver, authority
        self.clock, self.wall = monotonic, wall
        self.lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.observations = {}
        self.draining = False
        self.write_enabled = write_enabled

    def budget(self, generation, deadline):
        if self.draining or not self.authority.owned() or self.authority.generation != generation:
            raise NotOwner()
        remaining = min(deadline, self.authority.until-1) - self.clock()
        if remaining <= 0:
            raise NotOwner()
        return remaining

    def status(self):
        owned = not self.draining and self.authority.owned()
        with self.state_lock:
            observations = copy.deepcopy(self.observations)
        fresh = {cap:obs['value'] for cap,obs in observations.items()
                 if owned and obs['generation'] == self.authority.generation
                 and 0 <= self.clock()-obs['at'] < 15}
        return dict(device=self.device_id, generation=self.authority.generation if owned else None,
                    owned=owned, available=bool(fresh), draining=self.draining,
                    capabilities={k:v.public() for k,v in self.driver.capabilities.items()},
                    availability={k:k in fresh for k in self.driver.capabilities}, observed=fresh,
                    observed_at_by_capability={cap: observations[cap]['observed_at'] for cap in fresh},
                    fresh_for=min((15-(self.clock()-obs['at']) for cap,obs in observations.items() if cap in fresh), default=0),
                    observed_at=min((obs['observed_at'] for cap,obs in observations.items() if cap in fresh), default=None))

    def execute(self, request, deadline, admitted=lambda: True):
        action=request.get('action')
        if action not in ('get','set') or (action=='set' and not self.write_enabled):
            return dict(state='writes_disabled',observed=None)
        if action=='set':
            from toggle_contract import permitted
            try:
                if set(request)!={'action','device','generation','request_id','capability','value','deadline'} or request['device']!=self.device_id:
                    raise ValueError('Toggle fields')
                permitted(self.driver.capabilities[request['capability']],request['capability'],request['value'])
            except (KeyError,ValueError,TypeError):return dict(state='rejected',observed=None)
        if not self.lock.acquire(blocking=False):
            return dict(state='busy', observed=None)
        try:
            generation = request['generation']
            def budget():
                if (not admitted() or (action=='set' and not getattr(self.authority,'eligible',lambda:True)())):
                    raise NotOwner()
                return self.budget(generation, deadline)
            budget()
            cap = request['capability'];descriptor = self.driver.capabilities[cap]
            begin = getattr(self.driver, 'begin_poll', None)

            def observe(refresh):
                budget()
                if refresh and begin:
                    begin()
                value = descriptor.validate(self.driver.read(cap, budget))
                budget()
                with self.state_lock:
                    self.observations[cap] = dict(generation=generation, at=self.clock(),
                                                  observed_at=self.wall(), value=value)
                return value

            if action == 'get':
                return dict(state='confirmed', observed={cap: observe(request.get('refresh'))})

            # A lost ACK can follow a successful write. Only the read-back is retried.
            acknowledged = True
            try:
                self.driver.write(cap, request['value'], budget, request['request_id'])
            except (OSError, HTTPException, ValueError):
                acknowledged = False

            last = None
            for attempt in range(READBACK_ATTEMPTS):
                if attempt:
                    if budget() <= READBACK_DELAY:
                        break
                    time.sleep(READBACK_DELAY)
                try:
                    last = observe(True)
                except (OSError, HTTPException, ValueError):
                    continue
                actual = last['on'] if descriptor.kind == 'light' else last
                if actual is request['value']:
                    return dict(state='confirmed', observed={cap: last})

            budget()
            if acknowledged and last is not None:
                return dict(state='mismatch', observed={cap: last})
            return dict(state='unknown', observed=None)
        except Exception:
            # Keep the last confirmed value; status() expires it after 15 s, so a
            # single transient LAN miss does not flap Home Assistant availability.
            return dict(state='unknown', observed=None)
        finally:
            self.lock.release()

    async def drain(self):
        self.draining = True  # Prevent every later send, including retries.
        while self.lock.locked():
            await asyncio.sleep(.01)
        with self.state_lock:
            self.observations = {}
        # The controller then withdraws its permit. Never unlock voter grants early.


class RPC:
    def __init__(self, node, workers, key, core_allowed, wall=time.time, monotonic=clock):
        if node not in NODES or len(key) < 32:
            raise ValueError('Invalid RPC configuration')
        self.node,self.workers,self.key,self.core_allowed = node,workers,key,core_allowed
        self.wall,self.clock = wall,monotonic
        self.nonces,self.jobs,self.tasks = {},{},set()

    def _prune(self):
        self.nonces = {k:v for k,v in self.nonces.items() if self.clock()-v < 20}
        self.jobs = {k:v for k,v in self.jobs.items() if v['state']=='pending' or self.clock()-v['at'] < 120}

    def status(self, value, sender):
        if value == {'device':'*'}:
            return {'devices':[self.workers[k].status() for k in sorted(self.workers)]}
        if set(value) not in ({'device'}, {'device','request_id'}):
            raise ValueError('Invalid status fields')
        worker = self.workers[value['device']]
        result = worker.status()
        if 'request_id' in value:
            job = self.jobs.get((sender,value['request_id']))
            result['receipt'] = copy.deepcopy(job['result']) if job and job['request']['device']==value['device'] else None
        return result

    def submit(self, action, value, sender, core_generation):
        if action == "set":
            return {"state":"writes_disabled", "observed":None}
        required = {'device','generation','request_id','capability','deadline'}
        if action == 'set':
            required.add('value')
        if set(value) != required or len(encoded(value)) > 4096:
            raise ValueError('Invalid request fields')
        if any(not isinstance(value[k],str) or not re.fullmatch('[a-f0-9]{32}',value[k]) for k in ['generation','request_id']):
            raise ValueError('Invalid command identity')
        expiry = value['deadline']
        if type(expiry) not in (int,float) or not math.isfinite(expiry) or not 0 < expiry-self.wall() <= 6:
            raise ValueError('Expired request')
        worker = self.workers[value['device']]
        descriptor = worker.driver.capabilities[value['capability']]
        if action == 'set':
            if not descriptor.writable:
                raise ValueError('Read-only capability')
            descriptor.validate(value['value'])
        request = dict(value, action=action, core_generation=core_generation)
        key = sender,value['request_id']
        old = self.jobs.get(key)
        if old:
            if old['request'] != request:
                raise ValueError('Conflicting request ID')
            return copy.deepcopy(old['result'])
        self._prune()
        if len(self.jobs) >= 128 or len(self.tasks) >= 8:
            raise ValueError('RPC capacity')
        deadline = self.clock()+min(3.,expiry-self.wall())
        worker.budget(value['generation'],deadline)
        job = dict(request=request, state='pending', at=self.clock(), result=dict(state='pending', observed=None))
        self.jobs[key] = job
        task = asyncio.create_task(self._run(worker,job,deadline,sender,core_generation))
        self.tasks.add(task);task.add_done_callback(self.tasks.discard)
        return copy.deepcopy(job['result'])

    async def _run(self, worker, job, deadline, sender, core_generation):
        # No wait_for cancellation: retain the lane until the real thread has stopped.
        result = await asyncio.to_thread(worker.execute,job['request'],deadline,lambda:self.core_allowed(sender,core_generation))
        job.update(state='done', at=self.clock(), result=result)

    async def handle(self, raw, subject, reply):
        """NATS callback adapter returns a signed response or drops invalid input."""
        envelope = None
        try:
            if subject != PREFIX+'.control.'+self.node:
                return None
            envelope = unpack(raw,self.key)
            sender, ident = envelope['sender'],envelope['id']
            if envelope['recipient'] != self.node or reply != PREFIX+'.reply.'+sender+'.'+ident:
                return None
            self._prune()
            if (sender,ident) in self.nonces or len(self.nonces) >= 1024:
                return None
            self.nonces[sender,ident] = self.clock()
            if envelope.get('action') == 'set':
                return pack(dict(sender=self.node,recipient=sender,id=ident,at=self.wall(),
                                 ok=False,value={'state':'writes_disabled'}),self.key)
            # The protected Core bridge credential/admission must be checked separately
            # from envelope signature; worker-voter credentials cannot operate devices.
            core_generation = envelope.get('core_generation')
            if (not isinstance(core_generation,str) or not re.fullmatch('[a-f0-9]{32}',core_generation)
                    or not self.core_allowed(sender,core_generation)):
                raise ValueError('Core admission denied')
            value,action = envelope['value'],envelope['action']
            if action == 'status':
                result = self.status(value,sender)
            elif action in ('get','set'):
                result = self.submit(action,value,sender,core_generation)
            else:
                raise ValueError('Action not admitted')
            ok=True
        except Exception:
            if envelope is None:
                return None
            result,ok = {'state':'rejected'},False
        return pack(dict(sender=self.node,recipient=envelope['sender'],id=envelope['id'],
                         at=self.wall(),ok=ok,value=result),self.key)
