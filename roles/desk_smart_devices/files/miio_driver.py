"""Only cuco.plug.cp1 boolean switch power; no guessed metering or raw RPC."""
from driver import Capability
from miio_client import MiioClient


class MiioPlug:
    capabilities = {'power': Capability('switch', 'boolean', writable=True)}

    def __init__(self, declaration, secret):
        if declaration['model'] != 'cuco.plug.cp1':
            raise ValueError('Model not reviewed')
        self.client = MiioClient(declaration['ip'], secret['token'], declaration['did'])

    def read(self, capability, budget):
        if capability != 'power':
            raise ValueError('Unsupported capability')
        return self.client.call('get_properties', None, budget)

    def write(self, capability, value, budget, operation_id):
        from toggle_contract import power
        if capability!='power':raise ValueError('Unsupported capability')
        self.client.call('set_properties',power(capability,value),budget)
