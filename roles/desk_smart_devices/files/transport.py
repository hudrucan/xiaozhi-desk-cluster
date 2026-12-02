"""Bounded signed smart devices metadata RPC, following camera SharedRPC.

One connection/node for metadata/votes and the separate HA power subscription.
Node control RPC still rejects writes; only ToggleRPC admits power commands.
"""
import asyncio
import secrets
import time
from lease import clock
from protocol import pack, unpack
from worker import PREFIX


class SharedRPC:
    def __init__(self, config, controllers, connect=None):
        self.c, self.controllers = config, controllers
        self.node, self.key = config['node'],config['key']
        self.connect = connect
        self.bus = None
        self.pending, self.nonces = {},{}

    async def start(self):
        if self.connect is None:
            import nats
            self.connect = nats.connect
        self.bus = await self.connect(servers=self.c['servers'],user=self.c['nats']['user'],
                                     password=self.c['nats']['password'],name='desk-smart-devices-'+self.node,
                                     max_reconnect_attempts=-1,reconnect_time_wait=1,pending_size=131072)
        await self.bus.subscribe(PREFIX+'.control.'+self.node,cb=self.received,
                                 pending_msgs_limit=32,pending_bytes_limit=131072)
        await self.bus.subscribe(PREFIX+'.reply.'+self.node+'.*',cb=self.reply,
                                 pending_msgs_limit=64,pending_bytes_limit=262144)
        if self.c.get('write_enabled'):
            from toggle_rpc import ToggleRPC
            self.toggles=ToggleRPC(self.c,self.controllers)
            async def toggle(msg):await self.toggles.received(msg,self.bus)
            await self.bus.subscribe(PREFIX+'.set.'+self.node,cb=toggle,
                                     pending_msgs_limit=8,pending_bytes_limit=16384)
        await self.bus.flush(timeout=1)

    async def received(self, msg):
        try:
            v = unpack(msg.data,self.key)
            if (msg.subject != PREFIX+'.control.'+self.node or v['recipient'] != self.node
                    or msg.reply != PREFIX+'.reply.'+v['sender']+'.'+v['id']):
                return
            self.nonces = {k:t for k,t in self.nonces.items() if clock()-t < 20}
            ident = v['sender'],v['id']
            if ident in self.nonces or len(self.nonces) >= 1024:
                return
            self.nonces[ident] = clock()
            try:
                if v.get('action') == 'set':
                    result,ok = {'state':'writes_disabled'},False
                else:
                    value = v['value']
                    if not isinstance(value,dict) or set(value) != {'device','request'}:
                        raise ValueError('Invalid fields')
                    result = self.controllers[value['device']].rpc(v['action'],value['request'],v['sender'])
                    ok = True
            except Exception:
                result,ok = {'state':'rejected'},False
            await self.bus.publish(msg.reply,pack(dict(sender=self.node,recipient=v['sender'],
                id=v['id'],at=time.time(),ok=ok,value=result),self.key))
        except Exception:
            return  # Drop malformed/unauthenticated messages, never log credentials.

    async def reply(self,msg):
        try:
            v = unpack(msg.data,self.key)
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
                future.set_exception(ValueError('Smart devices RPC rejected'))
        except Exception:
            return

    async def call(self,controller,node,action,value):
        if action == 'set':
            return {'state':'writes_disabled'}
        if node == self.node:
            return controller.rpc(action,value,node)
        if len(self.pending) >= 32:
            raise ValueError('RPC capacity')
        ident = secrets.token_hex(16)
        future = asyncio.get_running_loop().create_future()
        self.pending[ident] = node,future
        try:
            await self.bus.publish(PREFIX+'.control.'+node,pack(dict(sender=self.node,recipient=node,
                id=ident,at=time.time(),action=action,value=dict(device=controller.device,request=value)),self.key),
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
