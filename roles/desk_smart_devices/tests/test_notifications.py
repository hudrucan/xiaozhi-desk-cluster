"""Local notification tests with an in-process driver and an HTTP opener double."""
import asyncio
from contextlib import nullcontext
from http.client import BadStatusLine
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT/'roles/desk_smart_devices/files'), str(ROOT/'roles/desk_homeassistant/files')]

from driver import Capability
from notifications import Notifications, validate_ntfy
from service import poll
from worker import Worker

CONFIG = {'base_url': 'http://192.168.1.186:2586', 'token': 't'*32}


class NotificationsTest(unittest.IsolatedAsyncioTestCase):
    async def run_rounds(self, capabilities, frames, device):
        """Frames carry owner generation, driver values, and an optional age at delivery."""
        now = 100
        index = 0
        current = None

        class Driver:
            def read(self, key, budget):
                budget()
                value = current[key]
                if isinstance(value, Exception):
                    raise value
                return value

        driver = Driver()
        driver.capabilities = capabilities
        controller = SimpleNamespace(owned=lambda: controller.generation is not None, until=1000)
        controller.worker = Worker(device['id'], driver, controller, monotonic=lambda: now)
        out = Notifications(CONFIG)

        def next_frame():
            nonlocal current
            controller.generation, current, _ = frames[index]

        class Rounds:
            def is_set(self):
                return index == len(frames)

            async def wait(self):
                nonlocal now, index
                index += 1
                if index < len(frames):
                    now += 5
                    next_frame()
                raise TimeoutError()

        async def execute(func, *args):
            nonlocal now
            result = func(*args)
            now += frames[index][2]
            return result

        next_frame()
        with patch('service.clock', lambda: now), patch('service.asyncio.to_thread', execute):
            await poll(controller, Rounds(), out, device)
        messages = []
        while not out.queue.empty():
            _, generation, title, body, _ = out.queue.get_nowait()
            messages.append((generation, title, body))
        return messages

    async def test_first_same_failed_and_expired_observations_do_not_publish(self):
        messages = await self.run_rounds({'power': Capability('light', 'light')}, [
            ('a', {'power': {'on': False}}, 0),
            ('a', {'power': {'on': False, 'brightness': 50}}, 0),
            ('a', {'power': TimeoutError()}, 0),
            ('a', {'power': {'on': True}}, 15),  # Confirmed, but expired when returned to poll.
            ('a', {'power': {'on': False}}, 0),
            ('a', {'power': {'on': True}}, 0),
            ('a', {'power': {'on': False}}, 0),
        ], {'id': 'bar_light', 'name': 'Bar light'})
        self.assertEqual(messages, [('a', 'Bar light', 'On'), ('a', 'Bar light', 'Off')])

    async def test_all_four_capabilities_and_new_owner_baseline(self):
        channels = {f'channel_{n}': Capability('switch', 'boolean') for n in range(1, 5)}
        channels['watts'] = Capability('sensor', 'number')
        off = {**dict.fromkeys(channels, False), 'watts': 0}
        on = {**dict.fromkeys(channels, True), 'watts': 1}
        messages = await self.run_rounds(channels, [
            ('a', off, 0), ('a', on, 0), ('a', {**on, 'watts': 8}, 0),
            (None, {}, 0), ('b', off, 0),
            ('b', {**off, 'channel_3': True}, 0),
            ('c', off, 0),  # Generation changed even without an observed standby round.
        ], {'id': 'dosing', 'name': 'Dosing', 'labels': {'channel_4': 'FE'}})
        self.assertEqual(messages, [
            ('a', 'Dosing', 'Macros: On'), ('a', 'Dosing', 'Water change: On'),
            ('a', 'Dosing', 'Micros: On'), ('a', 'Dosing', 'Fe: On'),
            ('b', 'Dosing', 'Micros: On'),
        ])

    async def test_delivery_failure_does_not_stop_consumer_or_backpressure_poll(self):
        cfg = Notifications(CONFIG)
        cfg.opener = Mock()
        cfg.opener.open.side_effect = [BadStatusLine('private response'), nullcontext()]
        controller = SimpleNamespace(owned=lambda: True, generation='a')
        for body in ('Micros: On', 'Micros: Off'):
            cfg.enqueue(controller, 'a', 'Dosing', body, 115)
        cfg.enqueue(controller, 'old', 'Dosing', 'Stale owner', 115)
        cfg.enqueue(controller, 'a', 'Dosing', 'Stale event', 100)
        async def inline(fn, *args):
            fn(*args)
        with patch('notifications.clock', lambda: 100), patch('notifications.asyncio.to_thread', inline):
            with self.assertLogs(level='WARNING') as logs:
                consumer = asyncio.create_task(cfg.run())
                try:
                    await asyncio.wait_for(cfg.queue.join(), 1)
                finally:
                    consumer.cancel()
                    await asyncio.gather(consumer, return_exceptions=True)
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn('private response', logs.output[0])
        self.assertEqual(cfg.opener.open.call_count, 2)
        for call, expected in zip(cfg.opener.open.call_args_list, [b'Micros: On', b'Micros: Off']):
            request = call.args[0]
            self.assertEqual(request.get_method(), 'POST')
            self.assertEqual(request.full_url, CONFIG['base_url']+'/desk-events')
            self.assertEqual(request.get_header('Authorization'), 'Bearer '+CONFIG['token'])
            self.assertEqual(request.get_header('Title'), 'Dosing')
            self.assertEqual(request.data, expected)
            self.assertEqual(call.kwargs['timeout'], 2)

    def test_optional_config_rejects_non_vip_routes_and_bad_tokens(self):
        validate_ntfy({})
        validate_ntfy(CONFIG)
        for url in ('https://192.168.1.186:2586', 'http://192.168.1.186:2586/topic',
                    'http://192.168.1.999:2586', 'http://10.10.10.11:2586'):
            with self.assertRaises(ValueError):
                validate_ntfy(dict(CONFIG, base_url=url))
        with self.assertRaises(ValueError):
            validate_ntfy(dict(CONFIG, token='short'))
