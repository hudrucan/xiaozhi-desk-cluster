"""Read-only per-device majority service. No token values in logs or HTTP."""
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
from driver import make_driver
from lease import clock
from protocol import NODES
from transport import SharedRPC
from worker import Worker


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
    if c.get('write_enabled') is not False:
        raise ValueError('writes_disabled: step 1 requires write_enabled=false')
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
        if (not re.fullmatch('[a-z0-9_]{1,64}',d['id']) or d.get('driver') != 'miio'
                or d.get('model') != 'cuco.plug.cp1' or type(d.get('did')) is not int or not 0 < d['did'] < 2**32):
            raise ValueError('Invalid device definition')
        if ipaddress.ip_address(d['ip']) not in ipaddress.ip_network('192.168.1.0/24'):
            raise ValueError('Device outside configured LAN')
    if not isinstance(c.get('servers'),list) or not c['servers'] or not all(
            s in ['nats://'+v+':4222' for v in expected.values()] for s in c['servers']):
        raise ValueError('Invalid mesh brokers')
    if set(c.get('nats',{})) != {'user','password'} or not all(isinstance(v,str) and v for v in c['nats'].values()):
        raise ValueError('Invalid NATS identity')
    return c


async def poll(controller,stop):
    while not stop.is_set():
        if controller.owned():
            worker = controller.worker
            request = dict(action='get',capability='power',generation=controller.generation)
            await asyncio.to_thread(worker.execute,request,clock()+3)
        try:
            await asyncio.wait_for(stop.wait(),5)
        except TimeoutError:
            pass


class Metadata:
    def __init__(self):
        self.lock = threading.Lock()
        self.payload = b'{"devices":[],"write_enabled":false}'
        self.at = 0.

    def update(self,controllers):
        body = json.dumps(dict(devices=[c.public() for c in controllers.values()],write_enabled=False),allow_nan=False).encode()
        with self.lock:
            self.payload = body
            self.at = clock()

    def handler(self):
        cache = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != '/status':
                    self.send_error(404)
                    return
                with cache.lock:
                    body = cache.payload
                    if clock()-cache.at > 1:
                        value = json.loads(body)
                        for device in value['devices']:
                            device.update(owner=None,generation=None,available=False,state='unknown',observed_at=None,observed={})
                        body = json.dumps(value).encode()
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self,*args):
                pass
        return Handler


async def serve(c,secrets,root='/var/lib/desk-aquarium',connect=None):
    validate(c)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM,signal.SIGINT):
        loop.add_signal_handler(sig,stop.set)
    controllers = {}
    transport = SharedRPC(c,controllers,connect)
    for d in c['devices']:
        controller = Controller(c,d,transport,root)
        controller.worker = Worker(d['id'],make_driver(d,secrets[d['id']]),controller)
        controllers[d['id']] = controller
    metadata = Metadata()
    server = http.server.HTTPServer((c['bind'],c['port']),metadata.handler())
    server.timeout = .5
    # Single bounded HTTP lane; socket timeout prevents stalled clients holding it forever.
    server.get_request_original = server.get_request
    def accepted():
        conn,peer = server.get_request_original()
        conn.settimeout(2)
        return conn,peer
    server.get_request = accepted
    thread = threading.Thread(target=server.serve_forever,daemon=True)
    tasks = []
    try:
        await transport.start()
        thread.start()
        tasks = [asyncio.create_task(c.run(stop)) for c in controllers.values()]
        tasks += [asyncio.create_task(poll(c,stop)) for c in controllers.values()]
        while not stop.is_set():
            metadata.update(controllers)
            try:
                await asyncio.wait_for(stop.wait(),.25)
            except TimeoutError:
                pass
    finally:
        # Revoke admission before awaiting real IO threads; voter grants are never released early.
        for controller in controllers.values():
            controller.stopping = True
        stop.set()
        await asyncio.gather(*(c.worker.drain() for c in controllers.values()))
        await asyncio.gather(*tasks,return_exceptions=True)
        await transport.close()
        if thread.is_alive():
            await asyncio.to_thread(server.shutdown)
            thread.join(timeout=3)
        server.server_close()


def main():
    try:
        c = private_json('/etc/desk-aquarium/config.json')
        validate(c)
        secrets = private_json('/etc/desk-aquarium/device-secrets.json')
        asyncio.run(serve(c,secrets))
    except Exception:
        raise SystemExit('Aquarium startup failed; configuration/dependency details withheld')


if __name__ == '__main__':
    logging.basicConfig(level=logging.WARNING)
    main()
