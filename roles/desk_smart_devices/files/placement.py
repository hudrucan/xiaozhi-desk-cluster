"""Camera placement policy adapted to smart devices's in-memory owned-device slots.

CPU EWMA and CPU+memory pressure formula follow desk_camera/files/health.py;
slot weight 100 follows camera Controller.placement_score. No device probes.
"""
import asyncio
import datetime
import json
import math
from pathlib import Path
import time
import urllib.request
from lease import clock
from rebalance import Rebalance


class Placement:
    def __init__(self, config, controllers, monotonic=clock):
        self.node = config['node']
        self.address = config['members'][self.node]
        self.controllers = controllers
        self.devices = sorted(d['id'] for d in config['devices'])
        self.members = sorted(config['members'])
        self.clock = monotonic
        self.rebalance = Rebalance(config,controllers,monotonic)
        self.lock = asyncio.Lock()  # Admission only; owner renewals never wait for this lock.
        self.local = None
        self.cpu = None
        self.at = 0.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def read_telemetry(self):
        with self.opener.open('http://'+self.address+':8010/local',timeout=.8) as response:
            value = json.loads(response.read(65536))
        age = time.time()-datetime.datetime.fromisoformat(value['observed_at'].replace('Z','+00:00')).timestamp()
        if (value.get('id') != self.node or value.get('online') is not True or not -3 < age < 15
                or type(value.get('cpu')) not in (int,float) or not math.isfinite(value['cpu'])
                or not 0 <= value['cpu'] <= 100):
            raise ValueError('Invalid node telemetry')
        memory = {k:int(v.split()[0]) for k,v in
                  (line.split(':',1) for line in Path('/proc/meminfo').read_text().splitlines())}
        value['memory_available_mib'] = memory['MemAvailable']//1024
        return value

    def update(self, value):
        sample = value['cpu']
        if (type(sample) not in (int,float) or not math.isfinite(sample) or not 0 <= sample <= 100
                or type(value.get('memory_available_mib')) not in (int,float)
                or not math.isfinite(value['memory_available_mib']) or value['memory_available_mib'] < 0):
            raise ValueError('Invalid node pressure')
        self.cpu = sample if self.cpu is None else .75*self.cpu+.25*sample
        self.local,self.at = value,self.clock()

    def score(self):
        fresh = self.local is not None and 0 <= self.clock()-self.at < 15
        memory = self.local['memory_available_mib'] if fresh else 0
        pressure = round((self.cpu if fresh else 100)+max(0,1024-memory)/32,2)
        return pressure+100*sum(controller.owned() for controller in self.controllers.values())

    def tie(self, device, node):
        # A hash can collide for every device. Cyclic equal-score preference starts
        # 2 devices as 1/1/0 and 5 as 2/2/1, independent of config insertion order.
        preferred = self.devices.index(device) % len(self.members)
        return (self.members.index(node)-preferred) % len(self.members)

    async def run(self, stop):
        while not stop.is_set():
            try:
                self.update(await asyncio.to_thread(self.read_telemetry))
            except Exception:
                pass  # Expired/missing telemetry scores conservatively; it never votes.
            try:
                await asyncio.wait_for(stop.wait(),1.5)
            except TimeoutError:
                pass
