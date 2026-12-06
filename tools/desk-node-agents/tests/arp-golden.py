"""Compare wire bytes to the deployed reference without creating raw sockets."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

root = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('peer_arp', root/'roles/xiaozhi_ingress/files/peer_arp.py')
legacy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(legacy)

config = dict(interface='wlan0', local_ip='192.168.1.101', peers=[
    dict(ip='192.168.1.102', mac='02:00:00:00:00:02'),
    dict(ip='192.168.1.103', mac='02:00:00:00:00:03'),
])
snapshot = {'vip':'192.168.1.186'}
local = dict(family='inet', local='192.168.1.101', prefixlen=24)
vip = dict(family='inet', local=snapshot['vip'], prefixlen=32)
link = dict(ifname='wlan0', address='02:00:00:00:00:01', flags=['UP'], addr_info=[local, vip])

for c, s, links in [
    (config, snapshot, [link]),
    (config, {'vip':'192.168.1.250'}, [dict(link, addr_info=[local, dict(vip,local='192.168.1.250')])]),
    (config, snapshot, [dict(link,addr_info=[local])]),
    (config, snapshot, [dict(link,flags=[])]),
    (config, snapshot, [dict(link,address=config['peers'][0]['mac'])]),
    (config, snapshot, [link,link]),
    (config, {'vip':'192.168.2.186'}, [link]),
    (dict(config,interface='lo'), snapshot, [link]),
    (dict(config,peers=config['peers'][:1]), snapshot, [link]),
]:
    result = subprocess.run([sys.argv[1], '--frames'],input=json.dumps(
        dict(config=c, snapshot=s, links=links)),text=True,capture_output=True,check=False)
    try:
        expected = [frame.hex() for frame in legacy.announcement_frames(c,s,links)]
    except ValueError:
        assert result.returncode == 1, result
    else:
        assert result.returncode == 0 and json.loads(result.stdout) == expected, result
