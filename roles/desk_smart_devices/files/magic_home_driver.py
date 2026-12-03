"""Model 0x06 RGBW observations and power-only control. Reference: lightinglibs/flux_led (MIT)."""
import socket
import time
import datetime
from driver import Capability

QUERY = bytes.fromhex('818a8b96')
TIMER_QUERY = bytes.fromhex('222a2b0f86')
SCHEDULE_INTERVAL = 300


def decode_timers(raw):
    """Six model-0x06 timer slots, as documented by flux_led; query only."""
    if (len(raw)!=88 or raw[0] not in (0x01,0xf0,0x0f,0x00) or raw[1]!=0x22
            or sum(raw[:-1])&255!=raw[-1]):
        raise ValueError('Unsupported/corrupt timers')
    rows=[]
    for offset in range(2,86,14):
        slot=raw[offset:offset+14]
        # flux_led serializes unused slots as 0f followed by thirteen zeros.
        if slot[0] in (0x00,0x0f) and not any(slot[1:]):continue
        if (slot[0] not in (0xf0,0x0f,0x00) or slot[4]>23 or slot[5]>59
                or slot[7]&1 or slot[13] not in (0xf0,0x0f)):
            raise ValueError('Invalid timer slot')
        at=f'{slot[4]:02}:{slot[5]:02}'
        if slot[7]:
            repeat={0xfe:'daily',0x3e:'weekdays',0xc0:'weekend'}.get(slot[7])
            if repeat is None:repeat=','.join(day for bit,day in enumerate(('Mon','Tue','Wed','Thu','Fri','Sat','Sun'),1) if slot[7]&(1<<bit))
        else:
            repeat='none'
            if any(slot[1:4]):
                at=f'{datetime.date(2000+slot[1],slot[2],slot[3]).isoformat()} {at}'
        kind='off' if slot[13]==0x0f else {0x00:'on_default',0x61:'on',0xa1:'on_sunrise',0xa2:'on_sunset'}.get(slot[8],f'on_mode_{slot[8]:02x}')
        rows.append(dict(type=kind,at=at,repeat=repeat,enabled=slot[0]==0xf0))
    return rows


def decode(raw):
    if (len(raw)!=14 or raw[:2]!=b'\x81\x06' or raw[2] not in (0x23,0x24)
            or sum(raw[:-1])&255!=raw[-1] or raw[3]!=0x61):
        raise ValueError('Unsupported/corrupt light state')
    # 0x61: static colour. No invented brightness for animation modes.
    return {'on':raw[2]==0x23,'rgb':list(raw[6:9]),'white':raw[9]}


class MagicHome:
    capabilities = {'power':Capability('light','light',writable=True)}

    def __init__(self,declaration,secret):
        if declaration['model']!='AK001-ZJ21413': raise ValueError('Unreviewed light model')
        self.ip = declaration['ip']
        self.metadata={'power':{}};self.schedule_due=0.

    def refresh_schedules(self,budget):
        if time.monotonic()<self.schedule_due:return
        self.metadata={'power':{}}
        remaining=budget()
        if remaining<.75:return
        self.schedule_due=time.monotonic()+SCHEDULE_INTERVAL
        end=time.monotonic()+min(.5,remaining-.2)
        def guarded():
            left=min(budget(),end-time.monotonic())
            if left<=0:raise TimeoutError('Timer query deadline')
            return left
        try:
            with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
                sock.settimeout(guarded());sock.connect((self.ip,5577))
                sock.settimeout(guarded());sock.sendall(TIMER_QUERY)
                raw=b''
                while len(raw)<88:
                    sock.settimeout(guarded());part=sock.recv(88-len(raw))
                    if not part:raise ValueError('Truncated timers')
                    raw+=part
                guarded()
            self.metadata={'power':{'timers':decode_timers(raw)}}
        except Exception:
            pass  # Optional schedule failure must not invalidate a good power read.

    def read(self,capability,budget):
        if capability!='power': raise ValueError('Unsupported capability')
        budget()
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
            sock.settimeout(min(.8,budget())); sock.connect((self.ip,5577)); budget()
            sock.settimeout(min(.8,budget())); sock.sendall(QUERY)
            raw = b''
            while len(raw)<14:
                sock.settimeout(min(.8,budget())); part = sock.recv(14-len(raw))
                if not part: raise ValueError('Truncated light state')
                raw += part
            budget()
        result=decode(raw)
        self.refresh_schedules(budget)
        return result

    def write(self,capability,value,budget,operation_id):
        from toggle_contract import power
        power(capability,value)
        if capability!='power':raise ValueError('Unsupported capability')
        raw=bytes([0x71,0x23 if value else 0x24,0x0f])
        raw+=bytes([sum(raw)&255])
        budget()
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
            sock.settimeout(min(.8,budget()));sock.connect((self.ip,5577));budget()
            sock.settimeout(min(.8,budget()));sock.sendall(raw);budget()
        # No command retry/optimistic ACK; read-back occurs on a new query socket.
