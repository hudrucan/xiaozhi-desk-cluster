"""Generate golden event and file states through the unchanged Python observer."""
import importlib.util
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('wifi', root/'roles/desk_wifi_watch/files/desk-wifi-watch.py')
wifi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wifi)
data = Path(sys.argv[1])
data.mkdir()
for d in ('run','state','proc/sys/kernel/random','proc/net','sys/class/net/wlan0/statistics'):
    (data/d).mkdir(parents=True,exist_ok=True)
(data/'proc/sys/kernel/random/boot_id').write_text('fixture-boot')
(data/'proc/net/wireless').write_text('unicode Wi-Fi hoạt động')
(data/'proc/net/route').write_text(
    'Iface Destination Gateway Flags RefCnt Use Metric Mask\n'
    'wlan0 00000000 0101A8C0 0003 0 0 42 00000000\n'
    'wlan0 00000000 0201A8C0 0003 0 0 41 00000000\n')
for key,num in [('rx_bytes',100),('tx_bytes',200)]:
    (data/'sys/class/net/wlan0/statistics'/key).write_text(str(num))
config = dict(management_peers=['192.168.1.102','192.168.1.103'],mesh_peers=['10.10.10.12','10.10.10.13'])

class Commands:
    def __init__(self, healthy, replies):
        self.healthy,self.replies = healthy,replies

    def run(self, argv, timeout=.6):
        fixture = {'ping': '' if self.healthy else None,
                   'ip': 'diagnostic text\n',
                   'nmcli': ('GENERAL.STATE:100 (connected)' if argv[3].startswith('GENERAL')
                             else r'*:02\:00\:00\:00\:00\:01:62'),
                   'journalctl': 'wlan0 firmware loaded\nwlan0 password=hidden\nunrelated'}
        return fixture[argv[0]]

    def pings(self, targets):
        assert len(targets) == len(self.replies)
        return self.replies

series = [(100,True,[False]*5),(130,False,[False,True,False,True,False]),
          (160,False,[False,True,False,True,False]),(190,False,[False,True,False,True,False]),
          (220,False,[False,False,False,True,False]),(250,False,[True,False,False,False,False]),
          (280,True,[False]*5),(850,True,[False]*5),
          (900,False,[False]*5),(1030,False,[False]*5)]
rows = []
for now,healthy,replies in series:
    events = []
    wall = float(1700000000+now)
    assert wifi.observe(config,Commands(healthy,replies),str(data),str(data/'run'),str(data/'state'),
                        now=float(now),wall=wall,emit=events.append) == 0
    rows.append(dict(now=now,wall=wall,healthy=healthy,replies=replies,events=events,
                     runtime=json.loads((data/'run/sample.json').read_text()),
                     persistent=json.loads((data/'state/state.json').read_text())))
print(json.dumps(dict(config=config,rows=rows)))
