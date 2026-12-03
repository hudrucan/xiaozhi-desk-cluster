"""Power-only write boundary, shared by driver and authenticated RPC admission."""
import re
import json
import math


def aquarium_capability(device, channel):
    if device == 'dosing' and channel in ('channel_1','channel_2','channel_3','channel_4'):
        return channel
    if device in ('bar_light','biotope_leds','aquarium_uv','co2_reactor') and channel is None:
        return 'power'
    raise ValueError('Unknown aquarium power control')


def power(capability, value):
    if (not isinstance(capability,str) or not re.fullmatch(r'power|channel_[1-4]',capability)
            or type(value) is not bool):
        raise ValueError('Only boolean power/channel toggles are permitted')
    return value


def permitted(descriptor, capability, value):
    power(capability,value)
    if (not descriptor.writable or descriptor.write_semantics!='absolute_state'
            or (descriptor.platform,descriptor.kind) not in (('switch','boolean'),('light','light'))):
        raise ValueError('Capability is not a power toggle')


def schedules(metadata):
    """Bounded public projection only. Never expose arbitrary device info/config."""
    if not isinstance(metadata,dict):return {'schedule_status':'not_available_local'}
    out={}
    for key in ('pulse','startup'):
        if metadata.get(key) in ('on','off','stay'):out[key]=metadata[key]
    for key,limit in (('pulse_width_ms',86400000),('countdown_seconds',86400)):
        if type(metadata.get(key)) is int and 0<=metadata[key]<=limit:out[key]=metadata[key]
    timers=[]
    source=metadata.get('timers')
    for row in metadata.get('timers',[])[:16] if isinstance(metadata.get('timers'),list) else []:
        if not isinstance(row,dict):continue
        clean={}
        for key in ('type','at','repeat','action','channel','timezone'):
            value=row.get(key)
            if isinstance(value,str) and re.fullmatch(r'[a-zA-Z0-9 :*/.,+_\-]{1,96}',value):clean[key]=value
        if type(row.get('enabled')) in (bool,int) and row['enabled'] in (0,1):clean['enabled']=bool(row['enabled'])
        if isinstance(row.get('color'),str) and re.fullmatch(r'#[0-9A-F]{6}',row['color']):clean['color']=row['color']
        if type(row.get('brightness')) is int and 0<=row['brightness']<=100:clean['brightness']=row['brightness']
        if clean:
            if len(json.dumps(dict(out,timers=timers+[clean])))>3200:break
            timers.append(clean)
    if isinstance(source,list):
        out['timers']=timers
        out['timers_scope']='device'
        if len(timers)<len(source):out['timers_truncated']=True
    out['schedule_status']='local_fields' if out else 'not_available_local'
    if metadata.get('schedule_status') in ('cloud','cloud_auth_expired','cloud_error','cloud_not_supported','cloud_stale'):
        out['schedule_status']=metadata['schedule_status']
    stamp=metadata.get('schedule_updated_at')
    if type(stamp) in (int,float) and math.isfinite(stamp) and stamp>0:out['schedule_updated_at']=stamp
    return out
