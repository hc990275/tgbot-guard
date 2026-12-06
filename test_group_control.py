"""Offline verification for per-group opt-in and permission guarding."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from group_control import GroupControl


class GroupControlTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'groups.json'
        self.control = GroupControl(self.path)

    def test_prune_non_groups_drops_private_and_invalid_entries(self):
        self.control.states = {'-1001': {'enabled': True}, '6055685055': {'enabled': False},
                               'abc': {'enabled': False}}
        removed = self.control.prune_non_groups()
        self.assertEqual(removed, {'6055685055': 'not-a-group', 'abc': 'invalid-id'})
        self.assertEqual(list(self.control.states), ['-1001'])
        self.assertEqual(json.loads(self.path.read_text('utf-8')), {'-1001': {'enabled': True}})

    def test_prune_non_groups_is_noop_when_all_entries_are_groups(self):
        self.control.set(-1001, True)
        before = self.control.generation
        self.assertEqual(self.control.prune_non_groups(), {})
        self.assertEqual(self.control.generation, before)

    async def test_enabled_group_requires_admin_and_both_permissions(self):
        bot = NS(id=99, get_chat_member=AsyncMock(return_value=NS(
            status='administrator', can_delete_messages=True, can_restrict_members=True)))
        self.assertTrue(await self.control.rights(bot, -1001, fresh=True))
        bot.get_chat_member.return_value = NS(
            status='administrator', can_delete_messages=True, can_restrict_members=False)
        self.assertFalse(await self.control.rights(bot, -1001, fresh=True))
        bot.get_chat_member.return_value = NS(status='member')
        self.assertFalse(await self.control.rights(bot, -1001, fresh=True))

    async def test_creator_is_allowed_without_admin_permission_flags(self):
        bot = NS(id=99, get_chat_member=AsyncMock(return_value=NS(status='creator')))
        self.assertTrue(await self.control.rights(bot, -1001, fresh=True))

    async def test_recent_permission_cache_is_reused_and_refresh_can_bypass_it(self):
        bot = NS(id=99, get_chat_member=AsyncMock(return_value=NS(
            status='administrator', can_delete_messages=True, can_restrict_members=True)))
        self.assertTrue(await self.control.rights(bot, -1001))
        bot.get_chat_member.return_value = NS(status='member')
        self.assertTrue(await self.control.rights(bot, -1001))
        self.assertEqual(bot.get_chat_member.await_count, 1)
        self.assertFalse(await self.control.rights(bot, -1001, fresh=True))
        self.assertEqual(bot.get_chat_member.await_count, 2)

    async def test_transient_probe_error_does_not_clear_existing_permission_or_pause_group(self):
        self.control.set(-1001, True)
        self.control._rights_cache[-1001] = (0, True)
        self.control._rights_ttl = -1
        bot = NS(id=99, get_chat_member=AsyncMock(side_effect=TimeoutError('synthetic timeout')))
        self.assertTrue(await self.control.active(bot, -1001))
        self.assertTrue(self.control.enabled(-1001))

    async def test_real_transport_errors_never_persist_permission_revocation(self):
        import httpx
        from telegram.error import NetworkError, TimedOut, RetryAfter, Forbidden
        for error in (httpx.ConnectError(''), NetworkError('httpx.ConnectError: '),
                      TimedOut(), RetryAfter(2), Forbidden('fixture'), RuntimeError('')):
            for cached in (None, (0, True), (0, False)):
                with self.subTest(error=type(error).__name__, cached=cached):
                    self.control.set(-1001, True, 'fixture enabled')
                    before = self.path.read_bytes()
                    self.control._rights_cache.clear()
                    if cached is not None:
                        self.control._rights_cache[-1001] = cached
                    bot = NS(id=99, get_chat_member=AsyncMock(side_effect=error))
                    result = await self.control.active(bot, -1001)
                    self.assertEqual(result, cached is not None and cached[1] is True)
                    self.assertEqual(self.path.read_bytes(), before)
                    self.assertTrue(self.control.enabled(-1001))

    async def test_fresh_probe_failure_cannot_enable_using_stale_positive_cache(self):
        self.control._rights_cache[-1001] = (0, True)
        bot = NS(id=99, get_chat_member=AsyncMock(side_effect=ConnectionError()))
        self.assertIsNone(await self.control.rights(bot, -1001, fresh=True))
        msg = NS(chat=NS(type='supergroup', id=-1001), text='开启群管',
                 from_user=NS(id=1), sender_chat=None, reply_text=AsyncMock())
        await self.control.command(NS(message=msg), NS(bot=bot), 1)
        self.assertFalse(self.control.enabled(-1001))
        self.assertFalse(self.path.exists())
        self.assertIn('保持不变', msg.reply_text.call_args.args[0])

    async def test_probe_recovers_without_manual_reenable_after_unknown(self):
        self.control.set(-1001, True)
        bot = NS(id=99, get_chat_member=AsyncMock(side_effect=[ConnectionError(), NS(
            status='administrator', can_delete_messages=True, can_restrict_members=True)]))
        self.assertFalse(await self.control.active(bot, -1001))
        self.assertTrue(self.control.enabled(-1001))
        self.assertTrue(await self.control.active(bot, -1001))

    async def test_owner_commands_are_consumed_but_only_configured_owner_can_change_state(self):
        chat = NS(type='supergroup', id=-1001, title='Fixture')
        non_owner = NS(message=NS(chat=chat, text='开启群管', from_user=NS(id=2), sender_chat=None))
        self.assertTrue(await self.control.command(non_owner, NS(bot=object()), 1))
        self.assertFalse(self.control.enabled(-1001))
        owner = NS(message=NS(chat=chat, text='开启群管', from_user=NS(id=1), sender_chat=None,
                              reply_text=AsyncMock()))
        bot = NS(id=99, get_chat_member=AsyncMock(return_value=NS(
            status='administrator', can_delete_messages=True, can_restrict_members=True)))
        self.assertTrue(await self.control.command(owner, NS(bot=bot), 1))
        self.assertTrue(self.control.enabled(-1001))
        self.assertEqual(json.loads(self.path.read_text('utf-8'))['-1001']['enabled'], True)

    async def test_permission_revocation_pauses_and_calls_cleanup_once(self):
        self.control.set(-1001, True)
        cleanup = AsyncMock()
        self.control.on_pause = cleanup
        update = NS(my_chat_member=NS(
            chat=NS(id=-1001, type='supergroup'),
            new_chat_member=NS(status='member', can_delete_messages=False,
                               can_restrict_members=False)))
        await self.control.membership(update, NS(bot=object()))
        self.assertFalse(self.control.enabled(-1001))
        self.assertEqual(cleanup.await_count, 1)

    async def test_bot_left_or_kicked_forgets_group_state(self):
        for status in ('left', 'kicked'):
            self.control.set(-1001, True)
            update = NS(my_chat_member=NS(chat=NS(id=-1001, type='supergroup'),
                                          new_chat_member=NS(status=status)))
            await self.control.membership(update, NS(bot=object()))
            self.assertNotIn('-1001', self.control.states)
            self.assertEqual(json.loads(self.path.read_text('utf-8')), {})

    async def test_private_chat_membership_never_becomes_a_controlled_group(self):
        update = NS(my_chat_member=NS(chat=NS(id=6055685055, type='private'),
                                      new_chat_member=NS(status='member')))
        await self.control.membership(update, NS(bot=object()))
        self.assertNotIn('6055685055', self.control.states)

    async def test_private_chat_membership_purges_stale_entry(self):
        self.control.set(6055685055, False, '历史误存')
        update = NS(my_chat_member=NS(chat=NS(id=6055685055, type='private'),
                                      new_chat_member=NS(status='kicked')))
        await self.control.membership(update, NS(bot=object()))
        self.assertNotIn('6055685055', self.control.states)
        self.assertEqual(json.loads(self.path.read_text('utf-8')), {})


if __name__ == '__main__':
    unittest.main()
