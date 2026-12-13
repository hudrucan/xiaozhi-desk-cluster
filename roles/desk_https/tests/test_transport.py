"""Real Caddy TLS -> Unix PROXY v2 -> source ACL; no production/DNS access."""
import base64
from contextlib import closing
import hashlib
import http.client
import http.server
import importlib.util
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import socketserver
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from fixture_env import fixture_env
from test_https import proxy, render

SIGNATURE=b'\r\n\r\n\0\r\nQUIT\n'


class Backend(socketserver.StreamRequestHandler):
    def handle(self):
        header=self.rfile.read(16)
        if len(header)!=16 or header[:12]!=SIGNATURE or header[12:14]!=b'\x21\x11':return
        addresses=self.rfile.read(struct.unpack('!H',header[14:16])[0])
        client=str(ipaddress.ip_address(addresses[:4]))
        line=self.rfile.readline();headers={}
        while line:
            line=self.rfile.readline()
            if line in (b'\r\n',b''):break
            key,value=line.decode().split(':',1);headers[key.lower()]=value.strip()
        status=200 if ipaddress.ip_address(client) in ipaddress.ip_network('192.168.1.0/24') else 403
        body=json.dumps({'client':client,'headers':headers}).encode()
        self.wfile.write(f'HTTP/1.1 {status} Result\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode()+body)


class PlainBackend(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'

    def do_GET(self):
        # BaseHTTPRequestHandler only accepts an HTTP request line: a binary
        # upstream PROXY preamble cannot produce this response.
        self.close_connection=True
        if self.headers.get('Upgrade','').lower()=='websocket':
            accept=base64.b64encode(hashlib.sha1((self.headers['Sec-WebSocket-Key']+
                '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101);self.send_header('Upgrade','websocket')
            self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
            while True:
                head=self.rfile.read(2)
                if len(head)!=2:return
                if head[0]&15==8:return
                size=head[1]&127
                if not head[1]&128 or size>125:return
                mask=self.rfile.read(4);body=self.rfile.read(size)
                body=bytes(b^mask[i%4] for i,b in enumerate(body))
                self.wfile.write(bytes([0x81,len(body)])+body);self.wfile.flush()
        else:
            body=json.dumps({'requestline':self.requestline,'headers':dict((k.lower(),v) for k,v in self.headers.items())}).encode()
            self.send_response(200);self.send_header('Connection','close');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)

    def log_message(self,*args):pass


@unittest.skipUnless(os.environ.get('CADDY_BIN'), 'Set CADDY_BIN to the native test build')
class Transport(unittest.TestCase):
    def test_real_tls_and_unix_proxy_preserve_client_and_ignore_spoofed_headers(self):
        haproxy_bin = os.environ.get('HAPROXY_BIN') or shutil.which('haproxy')
        if not haproxy_bin:
            self.skipTest('native HAProxy unavailable')
        with tempfile.TemporaryDirectory(prefix='desk-https-') as tmp:
            tmp=Path(tmp);sock=tmp/'backend.sock'
            backend=socketserver.UnixStreamServer(str(sock),Backend)
            thread=threading.Thread(target=backend.serve_forever,daemon=True);thread.start()
            plain=http.server.ThreadingHTTPServer(('127.0.0.1',0),PlainBackend)
            plain_thread=threading.Thread(target=plain.serve_forever,daemon=True);plain_thread.start()
            caddy=None
            singbox=None
            haproxy=None
            syslog=socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.addCleanup(syslog.close)
            syslog.bind(('127.0.0.1', 0))
            syslog.settimeout(.3)
            try:
                names=['cluster.huynm.dev','ntfy.cluster.huynm.dev','ha.cluster.huynm.dev','herdr.huynm.dev','jira.huynm.dev']
                cert,key=tmp/'cert.pem',tmp/'key.pem'
                openssl=tmp/'openssl.cnf';openssl.write_text('[req]\ndistinguished_name=dn\n[dn]\n[SAN]\nsubjectAltName='+','.join('DNS:'+name for name in names)+'\n')
                subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=cluster.huynm.dev','-config',str(openssl),'-extensions','SAN'],check=True,capture_output=True)
                ingress,fragment,config=render(desk_singbox_ingress_enabled=True)
                token = 'Test_token_' + 'x' * 32
                profile_path = f'/sb/{token}/profile.json'
                profile_body = b'{"fixture":"fake-profile-data"}\n'
                class SingboxBackend(http.server.BaseHTTPRequestHandler):
                    def do_GET(self):
                        body = {
                            profile_path: profile_body,
                            '/internal/ready': b'',
                            '/singbox/': b'sing-box',
                            '/singbox/api/settings': json.dumps({
                                'host': self.headers['Host'],
                                'scheme': self.headers['X-Forwarded-Proto'],
                            }).encode(),
                        }.get(self.path)
                        self.send_response(200 if body is not None else 404)
                        self.send_header('Content-Type', 'application/json')
                        self.send_header('Cache-Control', 'no-store')
                        self.end_headers()
                        if body:
                            self.wfile.write(body)

                    def do_POST(self):
                        self.send_response(404)
                        self.end_headers()

                    do_HEAD = do_POST

                    def log_message(self, *_args):
                        pass

                singbox = http.server.ThreadingHTTPServer(('127.0.0.1', 0), SingboxBackend)
                threading.Thread(target=singbox.serve_forever, daemon=True).start()
                with socket.socket() as reservation:
                    reservation.bind(('127.0.0.1', 0))
                    vip_port = reservation.getsockname()[1]
                cluster_socket = tmp / 'cluster.sock'
                active = proxy.https_candidate(ingress, fragment)
                https = active.split('# BEGIN DESK HTTPS CLUSTER\n', 1)[1].split('# END DESK HTTPS CLUSTER\n', 1)[0]
                https = https.replace('/run/haproxy/desk-https-cluster.sock user desk-caddy group desk-caddy',
                                      str(cluster_socket))
                parts = proxy.singbox_blocks(active)
                requests = parts['REQUESTS'].replace('src 192.168.1.0/24 10.77.0.0/24',
                                                     'src 192.168.1.0/24 10.77.0.0/24 127.0.0.2')
                upstreams = re.sub(r'10\.10\.10\.\d+:51857 source 10\.10\.10\.\d+',
                                   f'127.0.0.1:{singbox.server_port} source 127.0.0.1', parts['BACKEND'])
                settings = active.split('frontend xiaozhi_settings\n', 1)[1].split('\nbackend ', 1)[0]
                internal = next(line for line in settings.splitlines() if 'path_beg /internal/' in line)
                haproxy_config = tmp / 'haproxy.cfg'
                haproxy_config.write_text(
                    f'global\n    log 127.0.0.1:{syslog.getsockname()[1]} local0\n'
                    'defaults\n    mode http\n    log global\n'
                    '    timeout connect 1s\n    timeout client 3s\n    timeout server 3s\n'
                    f'frontend xiaozhi_settings\n    option httplog\n    bind 127.0.0.1:{vip_port}\n'
                    + https + requests + internal + '\n' + parts['ROUTE']
                    + f'    default_backend diagnostic\nbackend diagnostic\n    server echo {sock} send-proxy-v2\n'
                    + upstreams)
                validation = subprocess.run([haproxy_bin, '-c', '-f', str(haproxy_config)],
                                            capture_output=True, text=True)
                self.assertEqual(validation.returncode, 0, validation.stderr)
                haproxy = subprocess.Popen([haproxy_bin, '-db', '-f', str(haproxy_config)],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                for _ in range(100):
                    if cluster_socket.exists():
                        break
                    if haproxy.poll() is not None:
                        self.fail('native HAProxy exited')
                    time.sleep(.03)
                else:
                    self.fail('native HAProxy did not open the Unix listener')
                config = config.replace('\ncluster.huynm.dev {\n', '\ncluster.huynm.dev {\n\tlog\n')
                p=subprocess.run([os.environ['CADDY_BIN'],'adapt','--adapter','caddyfile','--config','/dev/stdin'],input=config,text=True,capture_output=True,env=fixture_env(tmp))
                self.assertEqual(p.returncode, 0, p.stderr)
                cfg=json.loads(p.stdout);cfg['admin']={'disabled':True}
                cfg['apps']['tls']={'certificates':{'load_files':[{'certificate':str(cert),'key':str(key)}]}}
                with socket.socket() as reservation:
                    reservation.bind(('127.0.0.1',0));port=reservation.getsockname()[1]
                server=next(iter(cfg['apps']['http']['servers'].values()))
                server['listen']=[f'127.0.0.1:{port}'];server['automatic_https']={'disable':True}
                server['tls_connection_policies']=[{}]
                server['listener_wrappers'][1]['allow']=['127.0.0.1/32']
                def localize(value):
                    if isinstance(value,dict):
                        if value.get('handler')=='reverse_proxy':
                            if value['upstreams'][0]['dial'] in ['192.168.1.168:7317','192.168.1.174:5173']:
                                self.assertNotIn('proxy_protocol',value.get('transport',{}))
                                value['upstreams']=[{'dial':f'127.0.0.1:{plain.server_port}'}]
                            elif value['upstreams'][0]['dial'] == 'unix//run/haproxy/desk-https-cluster.sock':
                                value['upstreams'] = [{'dial': 'unix/' + str(cluster_socket)}]
                            else:value['upstreams']=[{'dial':'unix/'+str(sock)}]
                        for item in value.values():localize(item)
                    elif isinstance(value,list):
                        for item in value:localize(item)
                localize(cfg)
                path=tmp/'caddy.json';path.write_text(json.dumps(cfg))
                with (tmp/'log').open('wb') as log:
                    caddy=subprocess.Popen([os.environ['CADDY_BIN'],'run','--config',str(path)],stdout=log,stderr=log,env=fixture_env(tmp))
                    for _ in range(100):
                        if caddy.poll() is not None:self.fail((tmp/'log').read_text())
                        try:
                            with socket.create_connection(('127.0.0.1',port),timeout=.1):break
                        except OSError:time.sleep(.05)
                    context=ssl.create_default_context(cafile=str(cert))
                    for name in names[:3]:
                        for client in ['192.168.1.123','203.0.113.10']:
                            prefix=SIGNATURE+b'\x21\x11\x00\x0c'+ipaddress.ip_address(client).packed+socket.inet_aton('127.0.0.1')+struct.pack('!HH',49152,port)
                            with socket.create_connection(('127.0.0.1',port),timeout=3) as raw:
                                raw.sendall(prefix)
                                with context.wrap_socket(raw,server_hostname=name) as tls:
                                    tls.sendall(f'GET / HTTP/1.1\r\nHost: {name}\r\nX-Forwarded-For: 192.168.1.101\r\nX-Forwarded-Proto: http\r\nX-Forwarded-Host: evil.example\r\nForwarded: for=192.168.1.101\r\nCF-Connecting-IP: 192.168.1.101\r\nConnection: close\r\n\r\n'.encode())
                                    response=tls.makefile('rb');status=int(response.readline().split()[1])
                                    while response.readline()!=b'\r\n':pass
                                    result=json.loads(response.read())
                            self.assertEqual(status,200 if client.startswith('192.168.1.') else 403)
                            self.assertEqual(result['client'],client)
                            self.assertEqual(result['headers']['x-forwarded-for'],client)
                            self.assertEqual(result['headers']['x-forwarded-proto'],'https')
                            self.assertEqual(result['headers']['x-forwarded-host'],name)
                            self.assertNotIn('forwarded',result['headers']);self.assertNotIn('cf-connecting-ip',result['headers'])
                    def request(client,path='/',local=False,name=None,method='GET',expected_headers=None):
                        name=name or pc_name
                        prefix=SIGNATURE+b'\x20\x00\x00\x00' if local else SIGNATURE+b'\x21\x11\x00\x0c'+socket.inet_aton(client)+socket.inet_aton('127.0.0.1')+struct.pack('!HH',49152,port)
                        with socket.create_connection(('127.0.0.1',port),timeout=3) as raw:
                            raw.sendall(prefix)
                            with context.wrap_socket(raw,server_hostname=name) as tls:
                                tls.sendall(f'{method} {path} HTTP/1.1\r\nHost: {name}\r\nX-Forwarded-For: 192.168.1.101\r\nX-Forwarded-Proto: http\r\nX-Forwarded-Host: evil.example\r\nForwarded: for=192.168.1.101\r\nCF-Connecting-IP: 192.168.1.101\r\nTrue-Client-IP: 192.168.1.101\r\nX-Real-IP: 192.168.1.101\r\nConnection: close\r\n\r\n'.encode())
                                response = http.client.HTTPResponse(tls, method=method)
                                response.begin()
                                for header, expected in (expected_headers or {}).items():
                                    self.assertEqual(response.getheader(header), expected)
                                return response.status,response.read()
                    for client in ['192.168.1.123', '10.77.0.3']:
                        self.assertEqual(request(client, profile_path, name=names[0], expected_headers={
                            'Content-Type': 'application/json', 'Cache-Control': 'no-store',
                        }), (200, profile_body))
                    for client, route_path, method in [
                        ('192.168.1.123', '/sb/wrong-token/profile.json', 'GET'),
                        ('192.168.1.123', f"/sb/{'y' * 43}/profile.json", 'GET'),
                        ('192.168.1.123', '/sb', 'GET'),
                        ('192.168.1.123', profile_path + '/extra', 'GET'),
                        ('192.168.1.123', profile_path, 'POST'),
                        ('192.168.1.123', profile_path, 'HEAD'),
                        ('10.10.10.11', profile_path, 'GET'),
                        ('203.0.113.10', profile_path, 'GET'),
                    ]:
                        self.assertEqual(request(client, route_path, name=names[0], method=method), (404, b''))
                    for client in ['192.168.1.123', '10.77.0.3', '203.0.113.10']:
                        status, body = request(client, '/singbox/api/settings', name=names[0],
                                               expected_headers={'Cache-Control': 'no-store'})
                        if client.startswith('203.'):
                            self.assertEqual((status, body), (404, b''))
                        else:
                            self.assertEqual(status, 200)
                            self.assertEqual(json.loads(body), {'host': names[0], 'scheme': 'https'})
                    for incoming in ('/internal', '/internal/ready', '/internal/seed'):
                        self.assertEqual(request('192.168.1.123', incoming, name=names[0])[0], 404)
                    self.assertEqual(request('192.168.1.123', '/singbox', name=names[0],
                                             expected_headers={'Location': '/singbox/'})[0], 308)

                    def direct(uri, ip='127.0.0.2', method='GET'):
                        host = f'192.168.1.186:{vip_port}'
                        with closing(http.client.HTTPConnection('127.0.0.1', vip_port, timeout=3,
                                                               source_address=(ip, 0))) as connection:
                            connection.request(method, uri, headers={
                                'Host': host, 'X-Forwarded-Proto': 'https',
                                'X-Forwarded-For': '192.168.1.101',
                            })
                            response = connection.getresponse()
                            return response.status, {key.lower(): value for key, value in response.getheaders()}, response.read()

                    status, headers, body = direct('/singbox')
                    self.assertEqual((status, headers['location']), (308, '/singbox/'))
                    self.assertEqual(direct('/singbox', method='HEAD')[0], 308)
                    self.assertEqual(direct('/singbox/')[2], b'sing-box')
                    status, _, body = direct('/singbox/api/settings')
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(body), {'host': f'192.168.1.186:{vip_port}', 'scheme': 'http'})
                    status, headers, body = direct(profile_path)
                    self.assertEqual((status, headers['cache-control'], body), (200, 'no-store', profile_body))
                    self.assertEqual(direct('/sb/wrong-token/profile.json')[0], 404)
                    self.assertEqual(direct(profile_path, '127.0.0.3')[0], 404)
                    self.assertEqual(direct('/singbox/', '127.0.0.3')[0], 404)
                    self.assertEqual(direct('/internal/ready')[0], 404)
                    self.assertEqual(direct('/internal/seed', method='POST')[0], 404)
                    # Invalid headers are rejected before any http-request rule runs.
                    with socket.create_connection(('127.0.0.1', vip_port), timeout=3) as raw:
                        raw.sendall(f'GET {profile_path} HTTP/1.1\r\nInvalid Header\r\n\r\n'.encode())
                        self.assertIn(b'400', raw.recv(256).split(b'\r\n')[0])
                    haproxy_logs = bytearray()
                    while True:
                        try:
                            haproxy_logs.extend(syslog.recv(8192))
                        except TimeoutError:
                            break
                    self.assertIn(b'GET /singbox/ HTTP/1.1', haproxy_logs)
                    self.assertIn(b' 400 ', haproxy_logs)
                    self.assertNotIn(b'/sb/', haproxy_logs)
                    logs = (tmp / 'log').read_text()
                    self.assertIn('http.log.access', logs)
                    self.assertNotIn(token, logs)
                    self.assertNotIn('fake-profile-data', logs)
                    for pc_name in names[3:]:
                        status,body=request('192.168.1.123');self.assertEqual(status,200)
                        result=json.loads(body);self.assertEqual(result['requestline'],'GET / HTTP/1.1')
                        headers=result['headers']
                        self.assertEqual(headers['x-forwarded-for'],'192.168.1.123')
                        self.assertEqual(headers['x-forwarded-proto'],'https')
                        self.assertEqual(headers['x-forwarded-host'],pc_name)
                        for header in ['forwarded','cf-connecting-ip','true-client-ip','x-real-ip']:self.assertNotIn(header,headers)
                        status,body=request('10.77.0.2');self.assertEqual(status,200)
                        self.assertEqual(json.loads(body)['headers']['x-forwarded-for'],'10.77.0.2')
                        for client in ['203.0.113.10','8.8.8.8','10.10.10.11']:
                            self.assertEqual(request(client)[0],403)
                        for client in ['192.168.1.123','10.77.0.2','203.0.113.10']:
                            self.assertEqual(request(client,'/__desk_https_health')[0],404)
                        for client in ['10.10.10.11','10.10.10.12','10.10.10.13']:
                            self.assertEqual(request(client,'/__desk_https_health'),(200,b'ok'))
                    # LOCAL takes its identity from the authenticated peer socket.
                    def localize_health(value):
                        if isinstance(value,dict):
                            for k,v in value.items():
                                if k=='remote_ip' and v=={'ranges':['10.10.10.11','10.10.10.12','10.10.10.13']}:
                                    value[k]={'ranges':['127.0.0.1']}
                                else:localize_health(v)
                        elif isinstance(value,list):
                            for item in value:localize_health(item)
                    caddy.terminate();caddy.wait(timeout=10);localize_health(cfg)
                    path.write_text(json.dumps(cfg))
                    caddy=subprocess.Popen([os.environ['CADDY_BIN'],'run','--config',str(path)],stdout=log,stderr=log,env=fixture_env(tmp))
                    for _ in range(100):
                        if caddy.poll() is not None:self.fail((tmp/'log').read_text())
                        try:
                            if all(request('127.0.0.1','/__desk_https_health',local=True,name=pc_name)[0]==200 for pc_name in names[3:]):break
                        except OSError:pass
                        time.sleep(.05)
                    else:self.fail('LOCAL health did not become ready')
            finally:
                if caddy:
                    caddy.terminate();caddy.wait(timeout=10)
                if haproxy:
                    haproxy.terminate();haproxy.wait(timeout=10)
                if singbox:
                    singbox.shutdown();singbox.server_close()
                backend.shutdown();backend.server_close();thread.join(timeout=2)
                plain.shutdown();plain.server_close();plain_thread.join(timeout=2)


if __name__=='__main__':unittest.main()
