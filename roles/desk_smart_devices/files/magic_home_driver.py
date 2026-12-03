"""Model 0x06 RGBW observations and power-only control. Reference: lightinglibs/flux_led (MIT)."""
import socket
import time
import colorsys
from driver import Capability

QUERY = bytes.fromhex('818a8b96')
# Surplife-app timer table (framed E0 06 = read). E0 05 is the write; never sent.
# Reference: asxzy/surplife protocol/timers.py. The legacy 22 2a 2b table on
# this firmware is stale and does not reflect the app schedules.
_TIMER_INNER = bytes([0xe0,0x06])
_TIMER_HEAD = bytes([0xb0,0xb1,0xb2,0xb3,0x00,0x01,0x01,0x01,0x00,len(_TIMER_INNER)])
TIMER_QUERY = _TIMER_HEAD+_TIMER_INNER+bytes([sum(_TIMER_HEAD+_TIMER_INNER)&255])
SCHEDULE_INTERVAL = 300
_DAYS = ('Mon','Tue','Wed','Thu','Fri','Sat','Sun')


def timer_frame_len(head):
    """Total response length from the 10-byte frame header."""
    if len(head)<10 or head[:4]!=b'\xb0\xb1\xb2\xb3' or head[4:6]!=b'\x00\x01':
        raise ValueError('Unsupported timers frame')
    return 10+(head[8]<<8|head[9])+1


def decode_timers(raw):
    """Surplife E0 06 timer records: slot, flag, hour, minute, 0, repeat, 0e e0 01 00, action, params."""
    if len(raw)<13 or len(raw)!=timer_frame_len(raw) or sum(raw[:-1])&255!=raw[-1]:
        raise ValueError('Unsupported/corrupt timers')
    body=raw[10:-1]
    if body[:2]!=_TIMER_INNER:raise ValueError('Unsupported timers payload')
    body=body[2:];rows=[];offset=0;seen=set()
    while offset<len(body):
        slot=body[offset]
        if not 1<=slot<=6 or slot in seen or offset+1>=len(body):raise ValueError('Invalid timer slot')
        seen.add(slot)
        if body[offset+1]==0x00:  # empty slot: slot byte plus six zeros
            offset+=7;continue
        record=body[offset+1:offset+21]
        if len(record)!=20 or record[1]>23 or record[2]>59 or record[4]&1 or record[5]!=0x0e:
            raise ValueError('Invalid timer slot')
        offset+=21
        mask=record[4]
        repeat=({0xfe:'daily',0x3e:'weekdays',0xc0:'weekend'}.get(mask)
                or ','.join(day for bit,day in enumerate(_DAYS,1) if mask&(1<<bit)) or 'once')
        action=record[9]
        row=dict(slot=slot,at=f'{record[1]:02}:{record[2]:02}',repeat=repeat,enabled=record[0]==0xf0)
        if action==0x24:row.update(type='off',action='off')
        elif action==0x23:row.update(type='on',action='on')
        elif action==0xa1:
            hue,sat,val=record[10]*2,record[11],record[12]
            if hue>360 or sat>100 or val>100:raise ValueError('Invalid timer colour')
            r,g,b=colorsys.hsv_to_rgb(hue/360,sat/100,1)
            row.update(type='color',action='on',color='#%02X%02X%02X'%(round(r*255),round(g*255),round(b*255)),brightness=val)
        elif action in (0x29,0x6b):row.update(type='scene',action='on')
        else:row.update(type=f'mode_{action:02x}')
        rows.append(row)
    return sorted(rows,key=lambda row:row['at'])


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
                raw=b'';want=10
                while len(raw)<want:
                    sock.settimeout(guarded());part=sock.recv(want-len(raw))
                    if not part:raise ValueError('Truncated timers')
                    raw+=part
                    if want==10 and len(raw)>=10:
                        want=timer_frame_len(raw)
                        if want>512:raise ValueError('Oversized timers')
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
