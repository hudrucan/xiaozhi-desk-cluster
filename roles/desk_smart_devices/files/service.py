"""Per-device majority service with optional power-only writes. No token values in logs or HTTP."""
import asyncio
import http.server
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import signal
import stat
import sys
import threading
from controller import Controller
from placement import Placement
from rebalance import settings
from driver import make_driver
from lease import clock
from notifications import Notifications, validate_ntfy
from protocol import NODES
from transport import SharedRPC
from worker import Worker

# HA polls every 5 s; rebuilding /status once a second keeps it fresh at a
# quarter of the former 4 Hz CPU cost. Older than 3 s means the loop stalled.
METADATA_CACHE = .25
METADATA_STALE = 3.

# These are the channel names shown by the Aquarium page.
DOSING_CHANNEL_LABELS = {
    'channel_1': 'Macros', 'channel_2': 'Water change',
    'channel_3': 'Micros', 'channel_4': 'Fe',
}


def private_json(path):
    fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != 0 or stat.S_IMODE(st.st_mode) != 0o600 or st.st_size > 262144:
            raise ValueError('Unsafe private configuration')
        with os.fdopen(fd,'rb',closefd=False) as stream:
            return json.load(stream)
    finally:
        os.close(fd)


def validate(c):
    settings(c)
    validate_ntfy(c.get('ntfy', {}))
    if type(c.get('write_enabled')) is not bool:raise ValueError('Invalid write flag')
    if c['write_enabled'] and (not isinstance(c.get('set_key'),str) or len(c['set_key'])<32 or c['set_key']==c.get('key')):
        raise ValueError('Separate HA toggle signing key required')
    if c.get('schema') != 1 or c.get('poll_seconds') != 5 or c.get('port') != 20227:
        raise ValueError('Unsupported service configuration')
    expected = dict(zip(NODES,['10.10.10.11','10.10.10.12','10.10.10.13']))
    if c.get('members') != expected or c.get('node') not in NODES or c.get('bind') != expected[c['node']]:
        raise ValueError('Exact three-node mesh required')
    if not c.get('eligible_nodes') or not set(c['eligible_nodes']) <= set(NODES):
        raise ValueError('Invalid eligible nodes')
    if not isinstance(c.get('key'),str) or len(c['key']) < 32:
        raise ValueError('Invalid signing key')
    if (len(c.get('devices',[])) not in range(1,17) or
            len({d['id'] for d in c['devices']}) != len(c['devices'])):
        raise ValueError('Invalid device catalog')
    for d in c['devices']:
        labels=d.get('labels',{})
        capabilities=d.get('capabilities',{'power':{}})
        if (not isinstance(labels,dict) or set(labels)-set(capabilities)
                or any(not isinstance(v,str) or len(v)>80
                       or any(ord(ch)<32 or ord(ch)==127 for ch in v) for v in labels.values())):
            raise ValueError('Invalid capability labels')
        if d.get('area') not in ('aquarium','workshop'):
            raise ValueError('Invalid device area')
        if (not re.fullmatch('[a-z0-9_]{1,64}',d['id']) or d.get('driver') not in ('miio','ewelink','tuya','magic_home')):
            raise ValueError('Invalid device definition')
        if d['driver']=='miio' and (d.get('model')!='cuco.plug.cp1'
                or type(d.get('did')) is not int or not 0<d['did']<2**32):
            raise ValueError('Invalid miIO definition')
        if d['driver']=='ewelink' and (d.get('model')!='CK-BL602-4SW-HS'
                or not re.fullmatch('[a-zA-Z0-9]{10}',d.get('deviceid',''))):
            raise ValueError('Invalid eWeLink definition')
        if d['driver']=='tuya' and (d.get('model') not in ('co2_reactor','printer_3d')
                or d.get('protocol') not in ('3.3','3.5')):
            raise ValueError('Invalid Tuya definition')
        if d['driver']=='magic_home' and d.get('model')!='AK001-ZJ21413':
            raise ValueError('Invalid Magic Home definition')
        if ipaddress.ip_address(d['ip']) not in ipaddress.ip_network('192.168.1.0/24'):
            raise ValueError('Device outside configured LAN')
    if not isinstance(c.get('servers'),list) or not c['servers'] or not all(
            s in ['nats://'+v+':4222' for v in expected.values()] for s in c['servers']):
        raise ValueError('Invalid mesh brokers')
    if set(c.get('nats',{})) != {'user','password'} or not all(isinstance(v,str) and v for v in c['nats'].values()):
        raise ValueError('Invalid NATS identity')
    return c


def poll_once(controller):
    worker = controller.worker
    deadline = clock()+3
    generation = controller.generation
    capabilities = worker.driver.capabilities
    confirmed = {}
    # Each capability keeps its own confirmed timestamp; a failed round keeps the
    # previous values, which worker.status() expires after 15 s.
    for index,capability in enumerate(capabilities):
        result = worker.execute(dict(action='get',capability=capability,generation=generation,refresh=index==0),deadline)
        if result['state']!='confirmed':
            break
        kind = capabilities[capability].kind
        if kind in ('boolean', 'light'):
            value = result['observed'][capability]
            if kind == 'light':
                value = value['on']
            confirmed[capability] = value, clock()
    return confirmed


async def poll(controller, stop, notifications=None, declaration=None):
    previous = {}
    previous_generation = None
    if notifications is not None:
        name = declaration.get('name') or declaration['id']
        labels = declaration.get('labels', {})
        if declaration['id'] == 'dosing':
            labels = {**labels, **DOSING_CHANNEL_LABELS}
        multi_power = sum(cap.kind in ('boolean', 'light')
                          for cap in controller.worker.driver.capabilities.values()) > 1
    while not stop.is_set():
        if controller.owned():
            generation = controller.generation
            if generation != previous_generation:
                previous.clear()
                previous_generation = generation
            confirmed = await asyncio.to_thread(poll_once,controller)
            if (notifications is not None and not stop.is_set()
                    and controller.owned() and controller.generation == generation):
                for capability, (power, stamp) in confirmed.items():
                    if not 0 <= clock() - stamp < 15:
                        continue
                    if capability in previous and power != previous[capability]:
                        message = 'On' if power else 'Off'
                        if multi_power:
                            label = labels.get(capability, '').strip() or capability.replace('_', ' ').title()
                            message = f'{label}: {message}'
                        notifications.enqueue(controller, generation, name, message, stamp + 15)
                    previous[capability] = power
        else:
            previous.clear()
            previous_generation = None
        try:
            await asyncio.wait_for(stop.wait(),5)
        except TimeoutError:
            pass


class Metadata:
    def __init__(self):
        self.lock = threading.Lock()
        self.payload = b'{"devices":[],"write_enabled":false}'
        self.at = 0.

    def update(self,controllers,cloud=None):
        rows=[]
        for controller in controllers.values():
            row=controller.public()
            driver=getattr(getattr(controller,'worker',None),'driver',None)
            metadata=getattr(driver,'metadata',None)
            if metadata and row['available'] and row['owner']==getattr(controller,'node',None):
                from toggle_contract import schedules
                row['metadata']={cap:schedules(metadata.get(cap,{})) for cap in driver.capabilities}
            if row['available'] and row['owner']==getattr(controller,'node',None) and 'metadata' not in row:
                row['metadata']={cap:{'schedule_status':'not_available_local'} for cap in driver.capabilities}
            if cloud and row['available'] and row['owner']==getattr(controller,'node',None):
                extra=cloud.metadata(controller.device,controller.generation)
                if extra:
                    # Device-wide list appears once, not once per outlet/measurement.
                    first=next(iter(driver.capabilities))
                    row.setdefault('metadata',{}).setdefault(first,{}).update(extra)
            rows.append(row)
        policy = next((getattr(getattr(c,'placement',None),'rebalance',None)
                       for c in controllers.values()),None)
        payload = dict(devices=rows,write_enabled=any(getattr(getattr(c,'worker',None),'write_enabled',False) for c in controllers.values()))
        if policy is not None: payload['rebalance'] = policy.status()
        body = json.dumps(payload,allow_nan=False).encode()
        if len(body)>60000:
            for row in rows:
                for value in row.get('metadata',{}).values():
                    if 'timers' in value:
                        value.pop('timers');value['timers_truncated']=True
            body=json.dumps(payload,allow_nan=False).encode()
        with self.lock:
            self.payload = body
            self.at = clock()

    def handler(self,refresh=None):
        cache = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != '/status':
                    self.send_error(404)
                    return
                if refresh is not None:refresh()
                with cache.lock:
                    body = cache.payload
                    if clock()-cache.at > METADATA_STALE:
                        value = json.loads(body)
                        for device in value['devices']:
                            device.update(owner=None,generation=None,available=False,state='unknown',observed_at=None,
                                          observed_at_by_capability={},observed={})
                            device.pop('metadata',None)
                        body = json.dumps(value).encode()
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self,*args):
                pass
        return Handler


async def serve(c,secrets,root='/var/lib/desk-smart-devices',connect=None,cloud_credentials=None,
                aquarium_socket=None):
    validate(c)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM,signal.SIGINT):
        loop.add_signal_handler(sig,stop.set)
    controllers = {}
    transport = SharedRPC(c,controllers,connect)
    placement = Placement(c,controllers)
    for d in c['devices']:
        controller = Controller(c,d,transport,root,placement=placement)
        driver=make_driver(d,secrets.get(d['id'],{}))
        expected={name:{k:v for k,v in descriptor.public().items() if k in ('platform','kind','unit') and v is not None}
                  for name,descriptor in driver.capabilities.items()}
        if 'capabilities' in d and d['capabilities']!=expected:
            raise ValueError('Capability catalog does not match driver')
        controller.worker = Worker(d['id'],driver,controller,write_enabled=c['write_enabled'])
        controllers[d['id']] = controller
    from cloud_schedules import CloudSchedules
    cloud=CloudSchedules(controllers,cloud_credentials or {},root)
    notifications = Notifications(c['ntfy']) if c.get('ntfy') else None
    metadata = Metadata()
    transport.refresh_status = lambda: metadata.update(controllers, cloud)
    async def fresh_metadata():
        if clock()-metadata.at >= METADATA_CACHE:
            metadata.update(controllers,cloud)
    def refresh_metadata():
        future = asyncio.run_coroutine_threadsafe(fresh_metadata(),loop)
        try:
            future.result(timeout=.75)
        except Exception:
            future.cancel()  # Existing stale projection still fails closed.
    server = http.server.HTTPServer((c['bind'],c['port']),metadata.handler(refresh_metadata))
    server.timeout = .5
    # Single bounded HTTP lane; socket timeout prevents stalled clients holding it forever.
    server.get_request_original = server.get_request
    def accepted():
        conn,peer = server.get_request_original()
        conn.settimeout(2)
        return conn,peer
    server.get_request = accepted
    handle_error_original = server.handle_error
    def handle_error(request, peer):
        # A reader that gave up (dashboard probe timeout) is not a service fault.
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, TimeoutError)):
            return
        handle_error_original(request, peer)
    server.handle_error = handle_error
    thread =threading.Thread(target=server.serve_forever,daemon=True)
    tasks = []
    notification_task = None
    submit_server = None
    try:
        if aquarium_socket:
            from aquarium_log import AquariumLog
            transport.aquarium = AquariumLog(root, c, transport)
        await transport.start()
        if aquarium_socket:
            from aquarium_submit import AquariumSubmit
            Path(aquarium_socket).unlink(missing_ok=True)
            submit = AquariumSubmit(c,controllers,transport.connect,transport.aquarium)
            submit_server = await asyncio.start_unix_server(submit.handle,aquarium_socket,limit=16384,backlog=8)
        thread.start()
        tasks = [asyncio.create_task(placement.run(stop)),
                 asyncio.create_task(placement.rebalance.run(stop))]
        tasks += [asyncio.create_task(c.run(stop)) for c in controllers.values()]
        tasks += [asyncio.create_task(poll(controllers[d['id']], stop, notifications, d))
                  for d in c['devices']]
        if notifications is not None:
            notification_task = asyncio.create_task(notifications.run())
        tasks.append(asyncio.create_task(cloud.run(stop)))
        if transport.aquarium:
            tasks.append(asyncio.create_task(transport.aquarium.repair(stop)))
        await stop.wait()
    finally:
        # Revoke admission before awaiting real IO threads; voter grants are never released early.
        for controller in controllers.values():
            controller.stopping = True
        if submit_server:
            submit_server.close()
            await submit_server.wait_closed()
        stop.set()
        if notification_task is not None:
            notification_task.cancel()
            await asyncio.gather(notification_task, return_exceptions=True)
        await asyncio.gather(*(c.worker.drain() for c in controllers.values()))
        await asyncio.gather(*tasks,return_exceptions=True)
        await transport.close()
        if thread.is_alive():
            await asyncio.to_thread(server.shutdown)
            thread.join(timeout=3)
        server.server_close()


def main():
    try:
        c = private_json('/etc/desk-smart-devices/config.json')
        validate(c)
        secrets = private_json('/etc/desk-smart-devices/device-secrets.json')
        path=Path('/etc/desk-smart-devices/cloud.json')
        try:cloud=private_json(path) if path.exists() else {}
        except Exception:
            logging.warning('Optional cloud credentials unavailable; local polling continues')
            cloud={}
        asyncio.run(serve(c,secrets,cloud_credentials=cloud,
                          aquarium_socket='/run/desk-smart-devices/aquarium.sock'))
    except Exception:
        raise SystemExit('Smart devices startup failed; configuration/dependency details withheld')


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    main()
