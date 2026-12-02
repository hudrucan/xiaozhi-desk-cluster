"""Draft protocol boundary: canonical capabilities, no device IO in the core."""
from dataclasses import dataclass
import math
from typing import Protocol


@dataclass(frozen=True)
class Capability:
    platform: str
    kind: str
    writable: bool = False
    unit: str | None = None
    write_semantics: str = 'absolute_state'

    def __post_init__(self):
        if self.write_semantics not in ('absolute_state', 'fire_once'):
            raise ValueError('Unsupported write semantics')

    def validate(self, value):
        if self.kind == 'trigger' and value is None:
            return None
        if self.kind == 'boolean' and type(value) is bool:
            return value
        if self.kind == 'number' and type(value) in (int, float) and math.isfinite(value):
            return value
        if self.kind == 'light' and isinstance(value, dict):
            if set(value) <= {'on', 'brightness', 'rgb', 'white'} and type(value.get('on')) is bool:
                if 'brightness' not in value or type(value['brightness']) is int and 0 <= value['brightness'] <= 255:
                    if ('rgb' not in value or isinstance(value['rgb'],list) and len(value['rgb'])==3
                        and all(type(x) is int and 0<=x<=255 for x in value['rgb'])) and (
                        'white' not in value or type(value['white']) is int and 0<=value['white']<=255):
                        return dict(value)
        raise ValueError('Invalid canonical capability value')

    def public(self):
        return dict(platform=self.platform, kind=self.kind, writable=self.writable,
                    write_semantics=self.write_semantics if self.writable else None, unit=self.unit)


class Driver(Protocol):
    capabilities: dict[str, Capability]

    def read(self, capability: str, budget): ...
    def write(self, capability: str, value, budget, operation_id: str): ...


def make_driver(declaration, secret):
    # Adding a protocol changes the driver registry, never worker/Core dispatch.
    from miio_driver import MiioPlug
    from ewelink_driver import EWeLink
    from tuya_driver import Tuya
    from magic_home_driver import MagicHome
    registry = {'miio': MiioPlug, 'ewelink': EWeLink, 'tuya': Tuya, 'magic_home': MagicHome}
    return registry[declaration['driver']](declaration, secret)
