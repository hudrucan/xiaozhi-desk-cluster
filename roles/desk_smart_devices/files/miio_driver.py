"""Only cuco.plug.cp1 boolean switch power; no guessed metering or raw RPC."""
from driver import Capability
from miio_client import MiioClient


class MiioPlug:
    capabilities = {'power': Capability('switch', 'boolean', writable=False)}

    def __init__(self, declaration, secret):
        if declaration['model'] != 'cuco.plug.cp1':
            raise ValueError('Model not reviewed')
        self.client = MiioClient(declaration['ip'], secret['token'], declaration['did'])

    def read(self, capability, budget):
        if capability != 'power':
            raise ValueError('Unsupported capability')
        return self.client.call('get_properties', None, budget)

    def write(self, capability, value, budget, operation_id):
        raise PermissionError('writes_disabled')
