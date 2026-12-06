"""Bounded signed smart devices metadata RPC, following camera SharedRPC.

One connection/node for metadata/votes and the separate HA power subscription.
Node control RPC still rejects writes; only ToggleRPC admits power commands.
"""
import asyncio
from collections import OrderedDict
import secrets
import time
from lease import clock
from protocol import pack, unpack
from worker import PREFIX
from aquarium_log import MAX_DOCUMENT, pack_document, unpack_document


class Rejected(ValueError):
    pass


class SharedRPC:
    def __init__(self, config, controllers, connect=None):
        self.c, self.controllers = config, controllers
        self.node, self.key = config['node'],config['key']
        self.connect = connect
        self.bus = None
        self.aquarium = None
        self.refresh_status = None
        self.pending, self.nonces = {},OrderedDict()
        self.status_batches = {}

    async def start(self):
        if self.connect is None:
            import nats
            self.connect = nats.connect
        self.bus = await self.connect(servers=self.c['servers'],user=self.c['nats']['user'],
                                     password=self.c['nats']['password'],name='desk-smart-devices-'+self.node,
                                     max_reconnect_attempts=-1,reconnect_time_wait=1,pending_size=131072)
        await self.bus.subscribe(PREFIX+'.control.'+self.node,cb=self.received,
                                 pending_msgs_limit=32,pending_bytes_limit=3 * MAX_DOCUMENT)
        await self.bus.subscribe(PREFIX+'.reply.'+self.node+'.*',cb=self.reply,
                                 pending_msgs_limit=64,pending_bytes_limit=3 * MAX_DOCUMENT)
        if self.c.get('write_enabled'):
            from toggle_rpc import ToggleRPC
            self.toggles=ToggleRPC(self.c,self.controllers,self.refresh_status)
            async def toggle(msg):await self.toggles.received(msg,self.bus)
            await self.bus.subscribe(PREFIX+'.set.'+self.node,cb=toggle,
                                     pending_msgs_limit=8,pending_bytes_limit=16384)
        await self.bus.flush(timeout=1)

    async def received(self, msg):
        try:
            v = unpack_document(msg.data,self.key)
            if (msg.subject != PREFIX+'.control.'+self.node or v['recipient'] != self.node
                    or msg.reply != PREFIX+'.reply.'+v['sender']+'.'+v['id']):
                return
            now = clock()
            while self.nonces and now-next(iter(self.nonces.values())) >= 20:
                self.nonces.popitem(last=False)
            ident = v['sender'],v['id']
            if ident in self.nonces or len(self.nonces) >= 1024:
                return
            self.nonces[ident] = now
            try:
                if v.get('action') == 'set':
                    result,ok = {'state':'writes_disabled'},False
                elif v['action'] == 'status_batch':
                    devices = v['value']
                    if (not isinstance(devices, list) or not devices or len(devices) > len(self.controllers)
                            or any(not isinstance(d, str) or d not in self.controllers for d in devices)
                            or len(set(devices)) != len(devices)):
                        raise ValueError('Invalid status batch')
                    result = {d:self.controllers[d].status() for d in devices}
                    ok = True
                elif v['action'].startswith('aquarium:') and self.aquarium is not None:
                    value = v['value']
                    result = await asyncio.to_thread(self.aquarium.rpc, value['name'],
                                                     v['action'].split(':', 1)[1], value['request'], v['sender'])
                    ok = True
                else:
                    value = v['value']
                    if not isinstance(value,dict) or set(value) != {'device','request'}:
                        raise ValueError('Invalid fields')
                    result = self.controllers[value['device']].rpc(v['action'],value['request'],v['sender'])
                    ok = True
            except Exception:
                result,ok = {'state':'rejected'},False
            encode = pack_document if v['action'].startswith('aquarium:') else pack
            await self.bus.publish(msg.reply,encode(dict(sender=self.node,recipient=v['sender'],
                id=v['id'],at=time.time(),ok=ok,value=result),self.key))
        except Exception:
            return  # Drop malformed/unauthenticated messages, never log credentials.

    async def reply(self,msg):
        try:
            v = unpack_document(msg.data,self.key)
            entry = self.pending.get(v['id'])
            if entry is None:
                return
            node,future = entry
            if (future.done() or v['sender'] != node or v['recipient'] != self.node
                    or msg.subject != PREFIX+'.reply.'+self.node+'.'+v['id']):
                return
            if v.get('ok') is True and isinstance(v.get('value'),dict):
                future.set_result(v['value'])
            else:
                future.set_exception(Rejected('Smart devices RPC rejected'))
        except Exception:
            return

    async def call(self,controller,node,action,value):
        if action == 'set':
            return {'state':'writes_disabled'}
        if node == self.node:
            return controller.rpc(action,value,node)
        if action == 'status' and value == {}:
            return await self.status(node,controller.device)
        return await self.request(node, action, dict(device=controller.device, request=value), pack)

    async def status(self,node,device):
        # Coalesce only calls queued in the same event-loop turn. No completed
        # result is cached, and grants still go through their own RPCs.
        queued = self.status_batches.get(node)
        if queued is None:
            devices = set()
            task = asyncio.create_task(self.status_batch(node,devices))
            task.add_done_callback(lambda done: None if done.cancelled() else done.exception())
            queued = self.status_batches[node] = (devices,task)
        devices,task = queued
        devices.add(device)
        try:
            return (await asyncio.shield(task))[device]
        except Rejected:
            # An old peer rejects the new action. Keep its individual RPC path.
            return await self.request(node,'status',dict(device=device,request={}),pack)

    async def status_batch(self,node,devices):
        del self.status_batches[node]
        return await self.request(node,'status_batch',sorted(devices),pack)

    async def call_aquarium(self, node, name, action, value):
        if self.bus is None or not getattr(self.bus, 'is_connected', True):
            raise ValueError('RPC unavailable')
        return await self.request(node, 'aquarium:' + action, dict(name=name, request=value), pack_document)

    async def request(self, node, action, value, encode):
        if len(self.pending) >= 32:
            raise ValueError('RPC capacity')
        ident = secrets.token_hex(16)
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = node,future
        try:
            await self.bus.publish(PREFIX+'.control.'+node,encode(dict(sender=self.node,recipient=node,
                id=ident,at=time.time(),action=action,value=value),self.key),
                reply=PREFIX+'.reply.'+self.node+'.'+ident)
            return await asyncio.wait_for(future,1.5)
        finally:
            self.pending.pop(ident,None)

    async def close(self):
        if hasattr(self,'toggles'):await self.toggles.close()
        for _,future in list(self.pending.values()):
            if not future.done():
                future.cancel()
        if self.bus:
            await self.bus.close()
