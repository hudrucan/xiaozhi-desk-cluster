"""Separate signed power subject. Voter/control RPC never admits device writes."""
import asyncio
import copy
import math
import re
import time
from lease import clock
from protocol import encoded,pack,unpack
from toggle_contract import aquarium_capability, permitted
from worker import PREFIX


class ToggleRPC:
    def __init__(self,config,controllers,refresh_status=None):
        self.c,self.controllers=config,controllers
        self.refresh_status=refresh_status
        self.jobs={};self.nonces={};self.tasks=set()

    async def received(self,msg,bus):
        if not self.c['write_enabled'] or msg.subject!=PREFIX+'.set.'+self.c['node']:return
        try:
            v=unpack(msg.data,self.c['set_key'])
        except Exception:
            return
        if (set(v)!={'sender','recipient','id','at','action','value'} or v['action']!='set'
                or v['recipient']!=self.c['node']):return
        prefix=PREFIX+'.set_reply.'+v['sender']+'.'
        aquarium=msg.reply==prefix+'aquarium.'+v['id']
        if not aquarium and msg.reply!=prefix+v['id']:return
        try:
            self.nonces={k:t for k,t in self.nonces.items() if clock()-t<20}
            nonce=v['sender'],v['id']
            if nonce in self.nonces or len(self.nonces)>=1024:return
            self.nonces[nonce]=clock()
            result=await self.submit(v['value'],v['sender'],aquarium=aquarium)
            out=pack(dict(sender=self.c['node'],recipient=v['sender'],id=v['id'],at=time.time(),ok=True,value=result),self.c['set_key'])
        except Exception:
            out=pack(dict(sender=self.c['node'],recipient=v['sender'],id=v['id'],at=time.time(),ok=False,value={'state':'rejected'}),self.c['set_key'])
        await bus.publish(msg.reply,out)

    async def submit(self,value,sender,aquarium=False):
        if (not isinstance(value,dict) or set(value)!={'device','generation','request_id','capability','value','deadline'}
                or len(encoded(value))>2048):raise ValueError('Toggle fields')
        for key in ('generation','request_id'):
            if not isinstance(value[key],str) or not re.fullmatch('[a-f0-9]{32}',value[key]):raise ValueError('Toggle identity')
        controller=self.controllers[value['device']];worker=controller.worker
        if aquarium:
            capability=value['capability']
            channel=None if capability=='power' else capability
            if controller.area!='aquarium' or aquarium_capability(value['device'],channel)!=capability:
                raise ValueError('Unknown aquarium power control')
        from toggle_contract import power
        power(value['capability'],value['value'])
        if value['capability'] not in worker.driver.capabilities:raise ValueError('Unknown capability')
        permitted(worker.driver.capabilities[value['capability']],value['capability'],value['value'])
        # Business ID survives envelope changes. Generation changes on service restart;
        # old-generation commands are refused even though this bounded receipt cache is RAM.
        self.jobs={k:j for k,j in self.jobs.items() if not j['done'] or clock()-j['at']<120}
        key=sender,value['request_id'];old=self.jobs.get(key)
        if old:
            if old['request']!=value:raise ValueError('Conflicting request ID')
            return copy.deepcopy(old['result'])
        expiry=value['deadline']
        if type(expiry) not in (int,float) or not math.isfinite(expiry) or not 0<expiry-time.time()<=3:
            raise ValueError('Expired toggle')
        if len(self.jobs)>=128:raise ValueError('Toggle capacity')
        deadline=clock()+min(3,expiry-time.time())
        worker.budget(value['generation'],deadline)
        job=dict(request=copy.deepcopy(value),done=False,at=clock(),result={'state':'pending','observed':None})
        self.jobs[key]=job
        # Retain the job even if the requester goes away; never cancel a live device thread.
        task=asyncio.create_task(self.run(worker,job,deadline))
        self.tasks.add(task);task.add_done_callback(self.tasks.discard)
        return await asyncio.shield(task)

    async def run(self,worker,job,deadline):
        result=await asyncio.to_thread(worker.execute,dict(job['request'],action='set'),deadline)
        if result['state'] == 'confirmed' and self.refresh_status is not None:
            # The HTTP thread serves cached bytes. Publish the new snapshot before the signed reply.
            self.refresh_status()
        job.update(done=True,at=clock(),result=result)
        return copy.deepcopy(result)

    async def close(self):
        await asyncio.gather(*self.tasks,return_exceptions=True)
