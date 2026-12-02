"""Root Core bridge -> least-privilege NATS power subject. No LAN device access."""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
from lease import clock
from protocol import NODES,pack,unpack

PREFIX='desk.ha.smart_devices'
CONFIG=Path('/etc/desk-homeassistant/smart-devices-control.json')


def load():
    fd=os.open(CONFIG,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=0 or stat.S_IMODE(s.st_mode)!=0o600 or s.st_size>16384:
            raise ValueError('Unsafe control configuration')
        with os.fdopen(fd,'rb',closefd=False) as stream:c=json.load(stream)
    finally:os.close(fd)
    if (set(c)!={'node','key','servers','nats'} or c['node'] not in NODES
            or not isinstance(c['key'],str) or len(c['key'])<32
            or not isinstance(c['servers'],list) or not c['servers']
            or any(s not in ['nats://10.10.10.'+str(i)+':4222' for i in (11,12,13)] for s in c['servers'])
            or set(c['nats'])!={'user','password'}):raise ValueError('Invalid control configuration')
    return c


async def toggle(agent,value,connect=None,config=None):
    def admitted():
        return (agent.owned() and agent.ready and agent.phase=='active'
                and not (agent.op and not agent.op.done()))
    if not admitted():raise ValueError('Core owner not ready')
    if (not isinstance(value,dict) or set(value)!={'device','node','generation','capability','value','request_id'}
            or not isinstance(value['device'],str) or not re.fullmatch('[a-z0-9_]{1,64}',value['device'])
            or not isinstance(value['capability'],str) or not re.fullmatch('power|channel_[1-4]',value['capability'])
            or type(value['value']) is not bool or value['node'] not in NODES
            or any(not isinstance(value[k],str) or not re.fullmatch('[a-f0-9]{32}',value[k]) for k in ('generation','request_id'))):
        raise ValueError('Power toggles only')
    c=await asyncio.to_thread(load) if config is None else config
    if c['node']!=agent.node:raise ValueError('Core node mismatch')
    generation=agent.generation
    ident=secrets.token_hex(16);reply=PREFIX+'.set_reply.'+agent.node+'.'+ident
    if connect is None:
        import nats
        connect=nats.connect
    bus=await connect(servers=c['servers'],user=c['nats']['user'],password=c['nats']['password'],
                      name='desk-smart-devices-core-'+agent.node,allow_reconnect=False,
                      max_reconnect_attempts=0,connect_timeout=1,pending_size=16384)
    future=asyncio.get_running_loop().create_future()
    async def received(msg):
        try:
            out=unpack(msg.data,c['key'])
            if (msg.subject!=reply or out['sender']!=value['node'] or out['recipient']!=agent.node or out['id']!=ident):return
            if not future.done():future.set_result(out)
        except Exception:return
    try:
        await bus.subscribe(reply,cb=received);await bus.flush(timeout=1)
        if not admitted() or agent.generation!=generation:raise ValueError('Core ownership changed')
        remaining=min(2.8,agent.until-clock()-1)
        if remaining<=0:raise ValueError('Core permit expiring')
        request={k:v for k,v in value.items() if k!='node'}
        request['deadline']=time.time()+remaining
        await bus.publish(PREFIX+'.set.'+value['node'],pack(dict(sender=agent.node,recipient=value['node'],
            id=ident,at=time.time(),action='set',value=request),c['key']),reply=reply)
        # Publish ONCE. Timeout/connection loss means unknown, never resubmit to another owner.
        out=await asyncio.wait_for(future,3.2)
        if not admitted() or agent.generation!=generation:raise ValueError('Core ownership changed; result unknown')
        return out.get('value') if out.get('ok') is True else {'state':'rejected','observed':None}
    except (TimeoutError,OSError):return {'state':'unknown','observed':None}
    finally:await bus.close()
