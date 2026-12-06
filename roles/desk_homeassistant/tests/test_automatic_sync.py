"""Exercise the real scheduling and online sync code with a fake HA clock."""
import ast
import asyncio
import math
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock


SOURCE = Path(__file__).resolve().parents[1] / 'files/desk_cluster/__init__.py'
WALL_START = 10000


class AutomaticSync(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 0
        self.ticks = 0
        self.limit = 0
        self.begins = []
        self.state = dict(task=None, stage='idle', error=None)
        self.hass = SimpleNamespace(is_running=True,
                                    async_create_background_task=self.background)
        self.status = dict(node='a', owner='a', state='active', ready=True,
                           pending_disk_changes=True, term=[1, 'a'],
                           checkpoint_revision=90, checkpoint_at=WALL_START - 1200)
        self.observe = lambda: {}
        self.reject_begin = False
        self.backup = AsyncMock(side_effect=self.publish)
        self.logger = Mock()
        tree = ast.parse(SOURCE.read_text())
        functions = {'start_sync', 'automatic_sync', 'sync_config'}
        tree.body = [
            node for node in tree.body
            if (isinstance(node, ast.AsyncFunctionDef) and node.name in functions)
            or (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id.startswith('AUTO_SYNC_'))
        ]
        self.scope = dict(
            asyncio=SimpleNamespace(sleep=self.tick, shield=asyncio.shield,
                                    CancelledError=asyncio.CancelledError),
            time=SimpleNamespace(monotonic=lambda: self.now, time=lambda: WALL_START + self.now),
            math=math, bridge=self.bridge, _LOGGER=self.logger,
        )
        exec(compile(tree, str(SOURCE), 'exec'), self.scope)

    @staticmethod
    def background(job, name):
        return asyncio.create_task(job, name=name)

    async def tick(self, delay):
        self.ticks += 1
        if self.ticks > self.limit:
            raise asyncio.CancelledError
        self.now += delay

    async def bridge(self, action, **kwargs):
        if action == 'status':
            return {**self.status, **self.observe()}
        if action == 'begin':
            self.begins.append(self.now)
            if self.reject_begin:
                raise ValueError('private details')
            return {'ticket': 'ticket'}
        raise AssertionError(action)

    async def publish(self, hass, state, ticket):
        self.assertIs(hass, self.hass)
        self.assertIs(state, self.state)
        self.assertEqual(ticket, 'ticket')
        state.update(task=None, stage='complete')
        return True

    async def run_ticks(self, ticks):
        self.limit = ticks
        self.scope['sync_config'] = self.backup
        with self.assertRaises(asyncio.CancelledError):
            await self.scope['automatic_sync'](self.hass, self.state)

    async def test_pending_observed_for_two_minutes_starts_shared_sync_once(self):
        await self.run_ticks(6)
        self.assertEqual(self.begins, [180])
        self.backup.assert_awaited_once()

    async def test_checkpoint_under_twenty_minutes_defers(self):
        self.status['checkpoint_at'] = WALL_START
        await self.run_ticks(20)
        self.assertEqual(self.begins, [1200])

    async def test_pending_gap_or_owner_epoch_change_resets_stability(self):
        self.observe = lambda: (dict(pending_disk_changes=False) if self.now == 120
                                else dict(term=[2, 'a']) if self.now >= 240 else {})
        await self.run_ticks(6)
        self.assertEqual(self.begins, [360])

    async def test_no_changes_or_ineligible_does_not_reserve(self):
        for fields in (dict(owner='b'), dict(state='starting'), dict(ready=False),
                       dict(pending_disk_changes=False), dict(pending_disk_changes=None),
                       dict(operation={'state': 'replicating'})):
            with self.subTest(fields=fields):
                self.observe = lambda: fields
                self.ticks = 0
                await self.run_ticks(4)
        self.observe = lambda: {}
        self.state['task'] = object()
        self.ticks = 0
        await self.run_ticks(4)
        self.state['task'] = None
        self.hass.is_running = False
        self.ticks = 0
        await self.run_ticks(4)
        self.assertEqual(self.begins, [])
        self.backup.assert_not_awaited()

    async def test_missing_checkpoint_uses_start_then_last_success(self):
        self.status.pop('checkpoint_at')
        await self.run_ticks(40)
        self.assertEqual(self.begins, [1200, 2400])

    async def test_reservation_rejection_backs_off_and_logs_no_details(self):
        self.reject_begin = True
        await self.run_ticks(8)
        self.assertEqual(self.begins, [180, 480])
        self.backup.assert_not_awaited()
        self.assertEqual(self.logger.warning.call_count, 2)
        self.assertNotIn('private details', str(self.logger.warning.call_args_list))

    async def test_failed_sync_backs_off_without_second_warning(self):
        async def failing(hass, state, ticket):
            state.update(task=None, stage='failed')
            return False

        self.backup.side_effect = failing
        await self.run_ticks(8)
        self.assertEqual(self.begins, [180, 480])
        self.assertEqual(self.backup.await_count, 2)
        self.logger.warning.assert_not_called()

    async def test_shared_sync_keeps_database_and_reports_publication_result(self):
        created = SimpleNamespace(backup_job_id='abcd1234')
        local = SimpleNamespace(async_get_backup=AsyncMock(),
                                get_backup_path=Mock(return_value=Path('backup.tar')))
        manager = SimpleNamespace(async_create_backup=AsyncMock(return_value=created),
                                  async_delete_backup=AsyncMock(),
                                  local_backup_agents={'backup.local': local})
        bridge = AsyncMock(side_effect=[{'accepted': True}, {'operation': {'state': 'complete'}}])
        self.scope.update(bridge=bridge, backup=SimpleNamespace(async_get_manager=lambda _: manager))
        self.limit = 1
        self.assertTrue(await self.scope['sync_config'](self.hass, self.state, 'ticket'))
        self.assertTrue(manager.async_create_backup.call_args.kwargs['include_database'])
        self.assertEqual(bridge.await_args_list[0].args, ('import',))
        self.assertEqual(bridge.await_args_list[0].kwargs['ticket'], 'ticket')
        manager.async_delete_backup.assert_awaited_once_with('abcd1234', agent_ids=['backup.local'])
        self.assertEqual(self.state['stage'], 'complete')
        self.assertIsNone(self.state['task'])
