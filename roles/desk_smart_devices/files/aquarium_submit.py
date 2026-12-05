"""Local aquarium power submission via the signed owner RPC."""
import asyncio
import json
import re
import secrets
import time

from protocol import NODES, pack, unpack
from toggle_contract import aquarium_capability, power
from worker import PREFIX
from config_journal import Failure


class AquariumSubmit:
    def __init__(self, config, controllers, connect, aquarium=None):
        self.config = config
        self.controllers = controllers
        self.connect = connect
        self.aquarium = aquarium
        self.active = 0

    async def handle(self, reader, writer):
        try:
            if self.active >= 8:
                result = {'state': 'busy'}
            else:
                self.active += 1
                try:
                    async with asyncio.timeout(4.3):
                        raw = await reader.readline()
                        if not raw.endswith(b'\n'):
                            return
                        request = json.loads(raw)
                        journal = self.aquarium is not None and isinstance(request, dict) and 'command' in request
                        if journal:
                            try:
                                result = await self.aquarium.handle(request)
                            except Failure as exc:
                                result = {'state': 'rejected', 'status': exc.code, 'error': exc.message}
                            except (ValueError, TypeError, OverflowError) as exc:
                                result = {'state': 'rejected', 'status': 400, 'error': str(exc)}
                        else:
                            if len(raw) > 512:
                                raise ValueError('Aquarium toggle is too large')
                            async with asyncio.timeout(4):
                                result = await self.submit(request)
                except (ValueError, TypeError):
                    result = {'state': 'rejected'}
                except Exception:
                    result = {'state': 'unknown'}
                finally:
                    self.active -= 1
            writer.write(json.dumps(result).encode() + b'\n')
            await asyncio.wait_for(writer.drain(), .25)
        except (OSError, TimeoutError):
            pass
        finally:
            writer.close()

    async def submit(self, request):
        config = self.config
        if not config['write_enabled']:
            return {'state': 'writes_disabled'}
        if (not isinstance(request, dict) or set(request) not in ({'device', 'on'}, {'device', 'channel', 'on'})
                or 'channel' in request and not isinstance(request['channel'], str)):
            raise ValueError('Invalid aquarium request')
        device = request['device']
        capability = aquarium_capability(device, request.get('channel'))
        on = power(capability, request['on'])
        controller = self.controllers.get(device)
        if controller is None or controller.area != 'aquarium' or controller.stopping:
            return {'state': 'unavailable'}
        row = controller.public()
        owner, generation = row['owner'], row['generation']
        if (owner not in NODES or not isinstance(generation, str) or not re.fullmatch('[a-f0-9]{32}', generation)
                or not row['available'] or capability not in row['observed']):
            return {'state': 'unavailable'}

        node, key = config['node'], config['set_key']
        ident = secrets.token_hex(16)
        reply = PREFIX + '.set_reply.' + node + '.aquarium.' + ident
        future = asyncio.get_running_loop().create_future()

        async def received(msg):
            try:
                out = unpack(msg.data, key)
                if (msg.subject == reply and out['sender'] == owner and out['recipient'] == node
                        and out['id'] == ident and not future.done()):
                    future.set_result(out)
            except (ValueError, KeyError, TypeError):
                pass

        # Use a short-lived connection with reconnect disabled so no write is
        # queued for replay after a connection loss.
        bus = None
        try:
            async with asyncio.timeout(.8):
                bus = await self.connect(servers=config['servers'], **config['nats'],
                                         name='desk-smart-devices-aquarium-' + node, allow_reconnect=False,
                                         max_reconnect_attempts=0, connect_timeout=.5, pending_size=16384)
                await bus.subscribe(reply, cb=received, pending_msgs_limit=4, pending_bytes_limit=16384)
                await bus.flush(timeout=.5)
            current = controller.public()
            if (controller.stopping or current['owner'] != owner or current['generation'] != generation
                    or not current['available'] or capability not in current['observed']):
                return {'state': 'unavailable'}
            now = time.time()
            value = dict(device=device, generation=generation, request_id=ident, capability=capability,
                         value=on, deadline=now + 2.8)
            await bus.publish(PREFIX + '.set.' + owner, pack(dict(sender=node, recipient=owner,
                              id=ident, at=now, action='set', value=value), key), reply=reply)
            out = await asyncio.wait_for(future, 3)
        finally:
            if bus is not None:
                await bus.close()

        result = out.get('value')
        if out.get('ok') is not True:
            return {'state': 'rejected'}
        if not isinstance(result, dict):
            return {'state': 'unknown'}
        state = result.get('state')
        observed = result.get('observed')
        actual = observed.get(capability) if isinstance(observed, dict) else None
        if device == 'bar_light':
            actual = actual.get('on') if isinstance(actual, dict) else None
        if state == 'confirmed' and actual is on:
            return {'state': 'confirmed', 'on': actual}
        if state in ('busy', 'rejected', 'writes_disabled', 'mismatch'):
            return {'state': state}
        return {'state': 'unknown'}
