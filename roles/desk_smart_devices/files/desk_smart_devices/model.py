"""Public catalog and fail-closed metadata selection; no device IO or credentials."""
import math
import re
import time

NODES = {'deskb1x':'10.10.10.11', 'deskb2x':'10.10.10.12', 'deskb3x':'10.10.10.13'}
MAX_AGE = 15


def canonical(descriptor,value):
    platform,kind=descriptor.get('platform'),descriptor.get('kind')
    if (platform,kind)==('switch','boolean'): return type(value) is bool
    if (platform,kind)==('sensor','number'):
        return type(value) in (int,float) and math.isfinite(value)
    if (platform,kind)==('light','light') and isinstance(value,dict):
        return (type(value.get('on')) is bool and set(value)<={'on','brightness','rgb','white'}
            and all(type(value[k]) is int and 0<=value[k]<=255 for k in ('brightness','white') if k in value)
            and ('rgb' not in value or isinstance(value['rgb'],list) and len(value['rgb'])==3
                 and all(type(x) is int and 0<=x<=255 for x in value['rgb'])))
    return False


def capability_labels(device, capabilities):
    labels = device.get('labels', {})
    if (not isinstance(labels, dict) or set(labels)-set(capabilities)
            or any(not isinstance(v, str) or len(v)>80
                   or any(ord(c)<32 or ord(c)==127 for c in v) for v in labels.values())):
        raise ValueError('Invalid capability labels')
    return {k:v.strip() for k,v in labels.items() if v.strip()}


def entity_name(device, capability):
    if capability == 'power':
        return None  # Main entity takes the device name, without repeating it.
    return device.get('labels', {}).get(capability) or {
        'power_w':'Power', 'voltage_v':'Voltage', 'current_a':'Current',
        'energy_kwh':'Energy',
    }.get(capability, capability.replace('_', ' ').title())


def catalog(value):
    if not isinstance(value,dict) or value.get('version') != 1:
        raise ValueError('Invalid smart devices catalog')
    devices = value.get('devices')
    if not isinstance(devices,list) or not 1 <= len(devices) <= 16:
        raise ValueError('Invalid smart devices devices')
    result = []
    for device in devices:
        ident = device.get('id')
        if not isinstance(ident,str) or not re.fullmatch('[a-z][a-z0-9_]{0,47}',ident):
            raise ValueError('Invalid device ID')
        if device.get('area') not in ('aquarium','workshop'):
            raise ValueError('Invalid device area')
        capabilities = device.get('capabilities')
        if not isinstance(capabilities,dict) or not 1 <= len(capabilities) <= 16:
            raise ValueError('Missing capability descriptors')
        for name,descriptor in capabilities.items():
            if (not re.fullmatch('[a-z][a-z0-9_]{0,31}',name)
                    or not isinstance(descriptor,dict) or set(descriptor)-{'platform','kind','unit'}
                    or (descriptor.get('platform'),descriptor.get('kind')) not in
                    [('switch','boolean'),('sensor','number'),('light','light')]
                    or ('unit' in descriptor and (descriptor['platform']!='sensor'
                        or descriptor['unit'] not in ('W','V','A','kWh')))):
                raise ValueError('Unsupported capability; extend the platform schema explicitly')
        result.append(dict(id=ident,area=device['area'],name=str(device.get('name',ident))[:80],capabilities=capabilities,
                           labels=capability_labels(device, capabilities)))
    if len({d['id'] for d in result}) != len(result):
        raise ValueError('Duplicate device')
    return result


def identity(device, capability, label=None):
    # Length framing prevents (a_b,c) colliding with (a,b_c).
    unique = f'desk_smart_devices:{len(device)}:{device}:{capability}'
    suffix = {'power_w':'power', 'voltage_v':'voltage', 'current_a':'current',
              'energy_kwh':'energy'}.get(capability, capability)
    if label and re.fullmatch(r'channel_[1-9][0-9]*', capability):
        suffix = re.sub('[^a-z0-9]+', '_', label.lower()).strip('_') or suffix
    suggested = device if capability == 'power' else f'{device}_{suffix}'
    return unique,suggested


def select(devices, responses, now=None):
    """Trust only an endpoint's own owner claim, never another node's peer cache."""
    now = time.time() if now is None else now
    result = {}
    for device in devices:
        claims = []
        for node,body in responses.items():
            if node not in NODES or not isinstance(body,dict) or type(body.get('write_enabled')) is not bool:
                continue
            rows = body.get('devices')
            if not isinstance(rows,list) or len(rows) > 16:
                continue
            rows = [r for r in rows if isinstance(r,dict) and r.get('device') == device['id']]
            if len(rows) == 1 and rows[0].get('owner') == node:
                claims.append(dict(rows[0],write_enabled=body['write_enabled']))
        row = claims[0] if len(claims) == 1 else {}
        stamp = row.get('observed_at')
        valid = (row.get('area') == device['area'] and row.get('available') is True and row.get('state') == 'available'
                 and isinstance(row.get('generation'),str)
                 and re.fullmatch('[a-f0-9]{32}',row['generation']) is not None
                 and type(stamp) in (int,float) and math.isfinite(stamp)
                 and 0 <= now-stamp < MAX_AGE and isinstance(row.get('observed'),dict))
        for cap,descriptor in device['capabilities'].items():
            value = row.get('observed',{}).get(cap) if valid else None
            metadata={}
            raw_metadata=row.get('metadata',{})
            raw_metadata=raw_metadata.get(cap,{}) if isinstance(raw_metadata,dict) else {}
            if valid and isinstance(raw_metadata,dict):
                for key in ('pulse','startup'):
                    if raw_metadata.get(key) in ('on','off','stay'): metadata[key]=raw_metadata[key]
                width=raw_metadata.get('pulse_width_ms')
                if type(width) is int and 0<=width<=86400000: metadata['pulse_width_ms']=width
            result[(device['id'],cap)] = dict(value=value if canonical(descriptor,value) else None,
                observed_at=stamp if valid and canonical(descriptor,value) else None)
            if valid:
                result[(device['id'],cap)].update(owner=row.get('owner'),generation=row['generation'],write_enabled=row['write_enabled'])
            schedule=raw_metadata.get('schedule_status') if isinstance(raw_metadata,dict) else None
            if schedule in ('local_fields','not_available_local'):metadata['schedule_status']=schedule
            remaining=raw_metadata.get('countdown_seconds') if isinstance(raw_metadata,dict) else None
            if type(remaining) is int and 0<=remaining<=86400:metadata['countdown_seconds']=remaining
            timers=raw_metadata.get('timers') if isinstance(raw_metadata,dict) else None
            if valid and isinstance(timers,list):
                clean=[]
                for timer in timers[:16]:
                    if not isinstance(timer,dict):continue
                    item={k:v for k,v in timer.items() if k in ('type','at','repeat') and isinstance(v,str)
                          and re.fullmatch(r'[a-zA-Z0-9 :*/.,+_\-]{1,96}',v)}
                    if type(timer.get('enabled')) is bool:item['enabled']=timer['enabled']
                    if item:clean.append(item)
                metadata['timers']=clean
                if raw_metadata.get('timers_scope')=='device':metadata['timers_scope']='device'
                if raw_metadata.get('timers_truncated') is True:metadata['timers_truncated']=True
            if valid and metadata: result[(device['id'],cap)]['metadata']=metadata
    return result
