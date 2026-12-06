"""Permanent trust and persistence retries, using only synthetic state/offline APIs."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from env_config import EnvSettings, atomic_write
from test_audit_repairs import load
from test_join_review_diagnostics import join_fixture
from test_moderation_closure import action_fixture


class PermanentJoinTrustTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        ns, bot, obs, user, chat = join_fixture()
        ns['_inspect_new_member'] = AsyncMock(return_value=(True, 'synthetic old violation'))
        return ns, bot, obs, user, chat

    async def test_trusted_skips_join_even_with_expired_suppression_and_old_bad_cache(self):
        ns, bot, obs, user, chat = self.fixture()
        ns['config']['trusted'] = [user.id]
        ns['RECENTLY_UNBANNED'][user.id] = time.monotonic() - 1
        ns['NEW_MEMBER_REVIEWS'][(chat.id, user.id)] = (time.monotonic(), (True, 'old violation'))
        self.assertEqual(await ns['inspect_new_member'](user, chat, bot), (False, ''))
        ns['_inspect_new_member'].assert_not_awaited()
        obs.mark_review.assert_not_called()
        bot.ban_chat_member.assert_not_awaited()
        bot.restrict_chat_member.assert_not_awaited()

    async def test_trusted_service_message_and_member_event_both_skip(self):
        for service_message in (False, True):
            with self.subTest(service_message=service_message):
                ns, bot, _, user, chat = self.fixture()
                ns['config']['trusted'] = [user.id]
                msg = NS(new_chat_members=[user]) if service_message else None
                self.assertEqual(await ns['inspect_new_member'](user, chat, bot, msg=msg), (False, ''))
                ns['_inspect_new_member'].assert_not_awaited()

    async def test_superadmin_skips_without_requiring_recent_unban(self):
        ns, bot, _, user, chat = self.fixture()
        ns['config']['admin_tg_id'] = user.id
        self.assertEqual(await ns['inspect_new_member'](user, chat, bot), (False, ''))
        ns['_inspect_new_member'].assert_not_awaited()

    async def test_trust_added_while_waiting_for_lock_beats_cached_violation(self):
        ns, bot, _, user, chat = self.fixture()
        ns['NEW_MEMBER_REVIEWS'][(chat.id, user.id)] = (time.monotonic(), (True, 'old violation'))

        @asynccontextmanager
        async def acquired_after_whitelist(*args):
            ns['config']['trusted'] = [user.id]
            yield

        ns['moderation_lock'] = acquired_after_whitelist
        self.assertEqual(await ns['inspect_new_member'](user, chat, bot), (False, ''))
        ns['_inspect_new_member'].assert_not_awaited()

    async def test_untrusted_user_still_enters_original_join_review(self):
        ns, bot, _, user, chat = self.fixture()
        ns['config']['trusted'] = [user.id + 1]
        ns['RECENTLY_UNBANNED'][user.id] = time.monotonic() - 1
        self.assertEqual(await ns['inspect_new_member'](user, chat, bot), (True, 'synthetic old violation'))
        ns['_inspect_new_member'].assert_awaited_once()
        self.assertNotIn(user.id, ns['RECENTLY_UNBANNED'])


class TrustPersistenceTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        ns, bot = action_fixture()
        bot.get_chat_member.return_value = NS(status='left')
        ns['config']['trusted'] = [42]
        return ns, bot

    async def test_existing_trusted_is_rewritten_without_duplicates(self):
        ns, bot = self.fixture()
        result = await ns['whitelist_user'](bot, 42)
        self.assertTrue(result.state_committed)
        self.assertEqual(ns['config']['trusted'], [42])
        ns['settings'].save.assert_called_once_with(ns['config'])
        ns['atomic_write'].assert_called_once_with(Path('/not-used/trusted.json'), '[42]')

    async def test_existing_trusted_write_failure_never_reports_success(self):
        for failure in ('settings', 'trusted_file'):
            with self.subTest(failure=failure):
                ns, bot = self.fixture()
                ns['observability'] = NS(emit=Mock())
                ns['pending']['-1001:42'] = {'deadline': 999999}
                timer = ns['timers']['-1001:42'] = Mock()
                writer = ns['settings'].save if failure == 'settings' else ns['atomic_write']
                writer.side_effect = OSError('SYNTHETIC_DISK_FAILURE')
                with self.assertRaises(OSError):
                    await ns['whitelist_user'](bot, 42)
                receipt = ns['record_audit'].call_args.kwargs['action_receipt']
                self.assertFalse(receipt.state_committed)
                self.assertEqual(int(receipt), 2)
                ns['observability'].emit.assert_any_call(
                    'action', 'unban_state_commit', 'failed', user_id=42, error_type='OSError')
                self.assertIn('-1001:42', ns['pending'])
                timer.cancel.assert_not_called()
                ns['save_state'].assert_not_called()

    async def test_retry_after_partial_trusted_write_repeats_both_persistence_steps(self):
        ns, bot = self.fixture()
        ns['config']['trusted'] = []
        ns['atomic_write'].side_effect = [OSError('SYNTHETIC_DISK_FAILURE'), None]
        with self.assertRaises(OSError):
            await ns['whitelist_user'](bot, 42)
        self.assertEqual(ns['config']['trusted'], [42])
        result = await ns['whitelist_user'](bot, 42)
        self.assertTrue(result.state_committed)
        self.assertEqual(ns['settings'].save.call_count, 2)
        self.assertEqual(ns['atomic_write'].call_count, 2)
        self.assertEqual(ns['config']['trusted'], [42])

    async def test_partial_remote_confirmation_does_not_rewrite_even_existing_trusted(self):
        ns, bot = self.fixture()
        bot.get_chat_member.side_effect = [NS(status='left'), NS(status='kicked')]
        result = await ns['whitelist_user'](bot, 42)
        self.assertFalse(result.state_committed)
        ns['settings'].save.assert_not_called()
        ns['atomic_write'].assert_not_called()

    async def test_explicit_no_trust_option_still_does_not_write_trust(self):
        ns, bot = self.fixture()
        ns['config']['trusted'] = []
        result = await ns['unban_user_everywhere'](bot, 42, add_to_trusted=False)
        self.assertTrue(result.state_committed)
        self.assertEqual(ns['config']['trusted'], [])
        ns['settings'].save.assert_not_called()
        ns['atomic_write'].assert_not_called()

    async def test_existing_in_memory_trust_survives_real_settings_reload_after_retry(self):
        ns, bot = self.fixture()
        with (tempfile.TemporaryDirectory(dir='/tmp/opencode') as directory,
              patch.dict('os.environ', {}, clear=True)):
            settings = EnvSettings(directory)
            ns['settings'] = settings
            ns['config'] = settings.load()
            ns['config']['trusted'] = [42]
            ns['atomic_write'] = atomic_write
            self.assertTrue((await ns['whitelist_user'](bot, 42)).state_committed)
            self.assertEqual(json.loads((Path(directory) / 'trusted.json').read_text()), [42])
            self.assertEqual(EnvSettings(directory).load()['trusted'], [42])


class StrictGodPersistenceTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        ns, bot = action_fixture()
        bot.get_chat_member.return_value = NS(status='left')
        ns.update(GOD_BANNED_USERS={'42': {'reason': 'synthetic'}},
                  BANNED_USERS={'42': {'reason': 'synthetic'}},
                  GOD_BANNED_FILE=Path('/not-used/god_banned.json'),
                  remove_banned_user=Mock())
        load(ns, 'clean_surrogates', 'save_god_banned_users', 'remove_god_banned_user',
             'purge_ban_records')
        return ns, bot

    async def test_strict_write_error_propagates_and_retains_row_for_retry(self):
        ns, _ = self.fixture()
        original = ns['GOD_BANNED_USERS']['42']
        ns['atomic_write'].side_effect = OSError('SYNTHETIC_DISK_FAILURE')
        with self.assertRaises(OSError):
            ns['remove_god_banned_user'](42, strict=True)
        self.assertIs(ns['GOD_BANNED_USERS']['42'], original)
        ns['logger'].info.assert_not_called()

    async def test_failed_god_removal_stops_trust_and_keeps_pending_timer(self):
        ns, bot = self.fixture()
        ns['pending']['-1001:42'] = {'deadline': 999999}
        timer = ns['timers']['-1001:42'] = Mock()
        ns['atomic_write'].side_effect = OSError('SYNTHETIC_DISK_FAILURE')
        with self.assertRaises(OSError):
            await ns['whitelist_user'](bot, 42)
        receipt = ns['record_audit'].call_args.kwargs['action_receipt']
        self.assertEqual(int(receipt), 2)
        self.assertFalse(receipt.state_committed)
        self.assertIn('可能部分变化', ns['record_audit'].call_args.args[4])
        self.assertIn('42', ns['GOD_BANNED_USERS'])
        self.assertEqual(ns['config']['trusted'], [])
        ns['settings'].save.assert_not_called()
        ns['save_state'].assert_not_called()
        timer.cancel.assert_not_called()

    async def test_retry_removes_restored_god_row_and_writes_empty_library(self):
        ns, bot = self.fixture()
        ns['atomic_write'].side_effect = OSError('SYNTHETIC_DISK_FAILURE')
        with self.assertRaises(OSError):
            await ns['whitelist_user'](bot, 42)
        ns['atomic_write'].side_effect = None
        ns['atomic_write'].reset_mock()
        result = await ns['whitelist_user'](bot, 42)
        self.assertTrue(result.state_committed)
        self.assertNotIn('42', ns['GOD_BANNED_USERS'])
        god_write = ns['atomic_write'].call_args_list[0]
        self.assertEqual(god_write.args[0], ns['GOD_BANNED_FILE'])
        self.assertEqual(json.loads(god_write.args[1]), {})

    async def test_default_background_save_remains_best_effort(self):
        ns, _ = self.fixture()
        ns['atomic_write'].side_effect = OSError('SYNTHETIC_DISK_FAILURE')
        ns['save_god_banned_users']()
        ns['logger'].error.assert_called_once_with(
            '保存 god_banned.json 失败 error=%s', 'OSError')

    async def test_strict_success_persists_remaining_rows_and_returns_removal_flag(self):
        ns, _ = self.fixture()
        ns['GOD_BANNED_USERS']['43'] = {'reason': 'other synthetic user'}
        self.assertTrue(ns['remove_god_banned_user'](42, strict=True))
        self.assertEqual(json.loads(ns['atomic_write'].call_args.args[1]), ns['GOD_BANNED_USERS'])
        self.assertEqual(set(ns['GOD_BANNED_USERS']), {'43'})
        self.assertFalse(ns['remove_god_banned_user'](42, strict=True))
        ns['atomic_write'].assert_called_once()


if __name__ == '__main__':
    unittest.main()
