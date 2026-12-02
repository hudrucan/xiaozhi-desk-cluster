"""Model 0x06 RGBW observations and power-only control. Reference: lightinglibs/flux_led (MIT)."""
import socket
import time
from driver import Capability

QUERY = bytes.fromhex('818a8b96')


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
        return decode(raw)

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
