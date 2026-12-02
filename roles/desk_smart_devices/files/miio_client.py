"""Small bounded miIO client; only the cp1 power property is admitted.

Every send rechecks the caller's BOOTTIME ownership/deadline budget. Set packets
are NEVER retried after dispatch: an absent ACK is an uncertain physical effect.
"""
import hashlib
import hmac
import json
import secrets
import socket
import struct
from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

HELLO = bytes.fromhex('21310020') + b'\xff' * 28


class Uncertain(Exception):
    """A write may have reached the device; do not blindly resend."""


class MiioClient:
    def __init__(self, ip, token, did, port=54321, timeout=.35, socket_factory=socket.socket):
        self.address, self.did = (ip, port), int(did)
        self.token = bytes.fromhex(token)
        if len(self.token) != 16 or self.token in (b'\0'*16, b'\xff'*16) or not 0 < self.did < 2**32:
            raise ValueError('Invalid private device configuration')
        self.key = hashlib.md5(self.token).digest()
        self.iv = hashlib.md5(self.key + self.token).digest()
        self.timeout, self.socket_factory = timeout, socket_factory

    def _crypt(self, value, decrypt=False):
        cipher = Cipher(algorithms.AES(self.key), modes.CBC(self.iv))
        if decrypt:
            operation = cipher.decryptor()
            plain = operation.update(value) + operation.finalize()
            unpad = padding.PKCS7(128).unpadder()
            return unpad.update(plain) + unpad.finalize()
        pad = padding.PKCS7(128).padder()
        plain = pad.update(value) + pad.finalize()
        operation = cipher.encryptor()
        return operation.update(plain) + operation.finalize()

    def encode(self, body, stamp):
        data = self._crypt(json.dumps(body, separators=(',', ':'), allow_nan=False).encode())
        header = struct.pack('!HHIII', 0x2131, 32+len(data), 0, self.did, stamp)
        return header + hashlib.md5(header+self.token+data).digest() + data

    def decode(self, data, ident):
        if len(data) < 48 or len(data) > 4096 or (len(data)-32) % 16:
            raise ValueError('Invalid miIO length')
        magic, size, reserved, did, _ = struct.unpack('!HHIII', data[:16])
        if magic != 0x2131 or size != len(data) or reserved != 0 or did != self.did:
            raise ValueError('Invalid miIO header')
        expected = hashlib.md5(data[:16]+self.token+data[32:]).digest()
        if not hmac.compare_digest(expected, data[16:32]):
            raise ValueError('Invalid miIO checksum')
        body = json.loads(self._crypt(data[32:], decrypt=True).rstrip(b'\0'))
        if not isinstance(body, dict) or body.get('id') != ident or 'error' in body:
            raise ValueError('Invalid miIO response binding')
        return body

    def call(self, method, value, budget):
        if method not in ('get_properties', 'set_properties') or method == 'get_properties' and value is not None or method == 'set_properties' and type(value) is not bool:
            raise ValueError('miIO method/property not admitted')
        write = method == 'set_properties'
        ident = secrets.randbelow(2**31-1)+1
        prop = dict(did='x', siid=2, piid=1)
        if write:
            prop['value'] = value
        with self.socket_factory(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(self.address)  # Kernel filters packets from other endpoints.
            hello = None
            for _ in range(3):
                sock.settimeout(min(self.timeout, budget()))
                budget();sock.send(HELLO)
                try:
                    packet = sock.recv(4097)
                    if len(packet) != 32 or packet[:4] != HELLO[:4] or int.from_bytes(packet[8:12], 'big') != self.did:
                        raise ValueError('Invalid hello identity')
                    hello = packet
                    break
                except socket.timeout:
                    continue
            if hello is None:
                raise TimeoutError('miIO hello timeout')
            stamp = (int.from_bytes(hello[12:16], 'big')+1) % 2**32
            request = self.encode(dict(id=ident, method=method, params=[prop]), stamp)
            for _ in range(1 if write else 3):
                sock.settimeout(min(self.timeout, budget()))
                budget()
                try:
                    sock.send(request)
                    response = self.decode(sock.recv(4097), ident)
                    budget()  # Expired or replaced ownership cannot publish a fresh observation.
                    rows = response.get('result')
                    if not isinstance(rows, list) or len(rows) != 1:
                        raise ValueError('Invalid single-property result')
                    row = rows[0]
                    if (not isinstance(row, dict) or row.get('did') != 'x'
                            or row.get('siid') != 2 or row.get('piid') != 1
                            or type(row.get('code')) is not int or row['code'] != 0):
                        raise ValueError('Property rejected or mismatched')
                    if write:
                        return None
                    if type(row.get('value')) is not bool:
                        raise ValueError('Invalid power value')
                    return row['value']
                except Exception as error:
                    if write:
                        raise Uncertain('Write dispatched; result uncertain') from None
                    if not isinstance(error, socket.timeout):
                        raise
            raise TimeoutError('miIO property timeout')
