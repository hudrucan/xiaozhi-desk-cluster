"""Conservative, node-wide one-device handoff; grants still use the HA Lease."""
import asyncio
import logging
import math
from lease import clock

LOG = logging.getLogger(__name__)


def settings(config):
    enabled = config.get('rebalance_enabled', True)
    hold = config.get('rebalance_hold_seconds', 60)
    cooldown = config.get('rebalance_cooldown_seconds', 60)
    if (type(enabled) is not bool or any(type(v) not in (int,float) or not math.isfinite(v)
            for v in (hold,cooldown)) or hold < 1 or cooldown < 60):
        raise ValueError('Invalid rebalance settings (hold >=1s, cooldown >=60s)')
    return enabled,hold,cooldown


class Rebalance:
    def __init__(self, config, controllers, monotonic=clock):
        self.enabled,self.hold,self.cooldown = settings(config)
        self.node,self.members = config['node'], sorted(config['members'])
        self.controllers,self.clock = controllers,monotonic
        self.hold_since = self.last_release_at = None
        self.cooldown_until = 0.

    def status(self):
        return dict(enabled=self.enabled,hold_since=self.hold_since,
                    last_release_at=self.last_release_at,cooldown_until=self.cooldown_until)

    def released(self):
        # Every voter records the same cluster handoff cooldown in its own BOOTTIME.
        now = self.clock()
        self.last_release_at = now
        self.cooldown_until = now+self.cooldown
        self.hold_since = None

    async def step(self):
        if not self.enabled:
            self.hold_since = None
            return
        started = self.clock()
        # A node without an owner cannot donate a device. Keep the full signed
        # fleet gate on every node that could donate.
        if not any(c.owned() for c in self.controllers.values()):
            self.hold_since = None
            return
        first = self.controllers[min(self.controllers)]
        replies = await first.fanout('fleet_status')
        if (set(replies) != set(self.members) or any(
                not isinstance(r.get('devices'),dict) or set(r['devices']) != set(self.controllers)
                for r in replies.values()) or not 0 <= self.clock()-started < 5):
            self.hold_since = None
            return
        grid = {d:{n:r['devices'][d] for n,r in replies.items()} for d in self.controllers}
        counts = dict.fromkeys(self.members,0)
        eligible = None
        mine = []
        for device,heads in grid.items():
            c = self.controllers[device]
            if (set(heads) != set(self.members) or any(
                    h.get('node') != n or h.get('definition') != c.definition
                    or h.get('voter_ready') is not True
                    or type(h.get('rebalance',{}).get('cooling')) is not bool
                    or h.get('draining') is not False
                    for n,h in heads.items())):
                self.hold_since = None
                return
            allowed = {n for n,h in heads.items() if h.get('eligible') is True}
            if eligible is None: eligible = allowed
            if allowed != eligible:
                self.hold_since = None
                return
            owners = [n for n,h in heads.items() if h.get('owned') is True]
            if (len(owners) != 1 or owners[0] not in allowed
                    or heads[owners[0]].get('remaining',0) <= self.clock()-started+1):
                self.hold_since = None
                return
            counts[owners[0]] += 1
            if owners[0] == self.node: mine.append(device)
        if self.node not in eligible or len(eligible) < 2:
            self.hold_since = None
            return
        leader = min(eligible,key=lambda n:(-counts[n],n))
        minimum = min(counts[n] for n in eligible if n != self.node)
        if leader != self.node or counts[self.node]-minimum < 2:
            self.hold_since = None
            return
        now = self.clock()
        if self.hold_since is None: self.hold_since = now
        cooling = now < self.cooldown_until or any(
            h['rebalance']['cooling'] for heads in grid.values() for h in heads.values())
        # Count a continuous stable imbalance during cooldown, but never release
        # until every reached voter reports the previous cooldown finished.
        if now-self.hold_since < self.hold or cooling:
            return
        # Highest stable ordinal first. Do not substitute a lower ordinal while
        # this device is busy; retry later without queuing behind an operation.
        device = max(mine)
        if await self.controllers[device].release_for_rebalance():
            LOG.info('Rebalancing smart devices: %s released %s (loads %s)',self.node,device,counts)

    async def run(self, stop):
        while not stop.is_set():
            try:
                await self.step()
            except Exception:
                self.hold_since = None
                LOG.warning('Smart devices rebalance deferred; details withheld')
            try: await asyncio.wait_for(stop.wait(),2)
            except TimeoutError: pass
