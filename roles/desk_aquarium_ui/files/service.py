"""Read-only aquarium projection; ingress Keepalived owns the shared VIP.
No commands, secrets, database, persistent cache or additional election."""
import concurrent.futures
import copy
import ipaddress
import json
import math
import re
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX=65536

def finite(v):return type(v) in (int,float) and math.isfinite(v)

def owns(vip):
    try:
        rows=json.loads(subprocess.check_output(['ip','-j','address','show'],timeout=1))
        return any(a.get('local')==vip for row in rows for a in row.get('addr_info',[]))
    except Exception:return False

def get(url):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open(url,timeout=1.5) as response:
            deadline=time.monotonic()+2
            raw=bytearray()
            while len(raw)<=MAX and time.monotonic()<deadline:
                chunk=response.read1(min(16384,MAX+1-len(raw)))
                if not chunk:return json.loads(raw)
                raw.extend(chunk)
            return None
    except Exception:return None

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def project(config,responses,now):
    devices=[]
    for device in config['devices']:
        claims=[]
        for node,value in responses.items():
            if not isinstance(value,dict):continue
            for row in value.get('devices',[]) if isinstance(value.get('devices'),list) else []:
                if isinstance(row,dict) and row.get('device')==device['id'] and row.get('owner')==node:claims.append(row)
        output=dict(id=device['id'],name=device['name'],state='Unavailable',timers=[])
        if len(claims)>1:output['state']='Owner conflict'
        elif len(claims)==1:
            row=claims[0];stamp=row.get('observed_at');observed=row.get('observed')
            if not finite(stamp) or now-stamp<0 or now-stamp>=15:output['state']='Stale'
            elif row.get('available') is not True or row.get('state')!='available':output['state']='Unknown'
            elif isinstance(observed,dict):
                values=[];metadata={}
                for cap,value in observed.items():
                    v=value
                    if type(v) is bool:values.append(v)
                    elif isinstance(v,dict) and type(v.get('on')) is bool:values.append(v['on'])
                    all_metadata=row.get('metadata',{})
                    m=all_metadata.get(cap,{}) if isinstance(all_metadata,dict) else {}
                    if not isinstance(m,dict):continue
                    if not metadata or str(m.get('schedule_status','')).startswith('cloud') or 'timers' in m:metadata=m
                output['state']='On' if any(values) else 'Off' if values else 'Unknown'
                status=metadata.get('schedule_status')
                output['schedule_status']=status if status in ('cloud','local_fields','cloud_auth_expired','cloud_stale','cloud_error','cloud_not_supported') else 'unknown'
                updated=metadata.get('schedule_updated_at')
                valid=status=='local_fields' or status=='cloud' and finite(updated) and 0<=now-updated<=630
                if status=='cloud_auth_expired':output['schedule_state']='Cloud auth expired'
                if valid:
                    for timer in metadata.get('timers',[])[:16] if isinstance(metadata.get('timers'),list) else []:
                        if not isinstance(timer,dict) or type(timer.get('enabled')) is not bool:continue
                        t={k:v for k,v in timer.items() if k in ('type','at','repeat','action','channel','timezone') and isinstance(v,str) and len(v)<=80 and all(ord(c)>=32 for c in v)}
                        color=timer.get('color');brightness=timer.get('brightness')
                        if isinstance(color,str) and re.fullmatch(r'#[0-9A-Fa-f]{6}',color):t['color']=color
                        if type(brightness) is int and 0<=brightness<=100:t['brightness']=brightness
                        t['enabled']=timer['enabled'];output['timers'].append(t)
                output['schedule_updated_at']=updated if finite(updated) else None
        devices.append(output)
    return dict(version=1,owner=config['node'],observed_at=now,devices=devices)

class Collector:
    def __init__(self,c,owner=owns,fetch=get):self.c=c;self.owner=owner;self.fetch=fetch;self.lock=threading.Lock();self.value={}
    def collect(self):
        value={}
        if self.owner(self.c['vip']):
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                values=list(pool.map(self.fetch,['http://'+n['private']+':20227/status' for n in self.c['members']]))
            if self.owner(self.c['vip']):value=project(self.c,dict(zip([n['id'] for n in self.c['members']],values)),time.time())
        with self.lock:self.value=value
    def snapshot(self):
        if not self.owner(self.c['vip']):return {}
        with self.lock:value=copy.deepcopy(self.value)
        return value if value and 0<=time.time()-value['observed_at']<15 else {}

def main():
    import sys
    c=json.load(open(sys.argv[1]));collector=Collector(c)
    allowed={n['private'] for n in c['members']}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):self.send_error(405)
        def do_GET(self):
            if self.client_address[0] not in allowed:self.send_error(403);return
            if self.path!='/status':self.send_error(404);return
            value=collector.snapshot();raw=json.dumps(value).encode()
            self.send_response(200 if value else 503);self.send_header('Cache-Control','no-store');self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    class Server(ThreadingHTTPServer):
        def get_request(self):
            connection,address=super().get_request();connection.settimeout(2);return connection,address
    server=Server((c['bind'],20228),Handler);server.daemon_threads=True
    threading.Thread(target=server.serve_forever,daemon=True).start()
    while True:collector.collect();time.sleep(5)
if __name__=='__main__':main()
