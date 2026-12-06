"""Offline admin-action reliability tests; no real user, credentials or network."""
import ast
import asyncio
import html
import json
from pathlib import Path
import re
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

import observability as obs
from action_result import ActionResult, refresh_action_result
from test_audit_repairs import load
from test_moderation_closure import action_fixture


class UnbanStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_action_receipt_refreshes_latest_ban_and_unban_state(self):
        for action, member, expected in (
                ('ban', NS(status='kicked', until_date=None), 'banned'),
                ('ban', NS(status='member'), 'not_banned'),
                ('unban', NS(status='left'), 'not_banned'),
                ('unban', NS(status='kicked', until_date=None), 'still_banned')):
            bot = NS(get_chat_member=AsyncMock(return_value=member))
            result = ActionResult(action, [dict(chat_id=-1001, title='Fixture', status='unknown')])
            refreshed = await refresh_action_result(bot, result, 42)
            self.assertEqual(refreshed.rows[0]['current_state'], expected)
            bot.get_chat_member.assert_awaited_once_with(-1001, 42)

    async def test_action_receipt_keeps_unknown_on_member_refresh_error(self):
        bot = NS(get_chat_member=AsyncMock(side_effect=TimeoutError('fixture')))
        result = ActionResult('ban', [dict(chat_id=-1001, status='confirmed')])
        refreshed = await refresh_action_result(bot, result, 42)
        self.assertEqual(refreshed.rows[0]['status'], 'confirmed')
        self.assertEqual(refreshed.rows[0]['current_state'], 'unknown')

    async def test_refresh_preserves_action_ledger_commit_cleanup_and_original_rows(self):
        row = dict(chat_id=-1001, status='failed', stage='unban_api',
                   error_type='Forbidden', cleanup={'accepted': 2})
        result = ActionResult('unban', [row], notes=['fixture'])
        result.state_committed = False
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='restricted')))
        refreshed = await refresh_action_result(bot, result, 42)
        self.assertEqual(int(refreshed), 0)
        self.assertFalse(refreshed.state_committed)
        self.assertEqual(refreshed.rows[0]['status'], 'failed')
        self.assertEqual(refreshed.rows[0]['error_type'], 'Forbidden')
        self.assertEqual(refreshed.rows[0]['current_state'], 'not_banned')
        self.assertNotIn('current_state', result.rows[0])
        self.assertEqual(refreshed.as_dict()['groups'][0]['cleanup'], {'accepted': 2})

    async def test_refresh_missing_duration_is_unknown_and_cancellation_propagates(self):
        result = ActionResult('ban', [dict(chat_id=-1001, status='confirmed')])
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='kicked')))
        refreshed = await refresh_action_result(bot, result, 42)
        self.assertEqual(refreshed.rows[0]['current_state'], 'unknown')
        bot.get_chat_member.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await refresh_action_result(bot, result, 42)

    async def test_remote_confirmation_precedes_every_local_mutation(self):
        ns, bot = action_fixture()
        ns['pending']['-1001:42'] = {'deadline': 999999}
        timer = ns['timers']['-1001:42'] = Mock()
        ns['FAST_TRACK']['42'] = 'existing exemption'
        ns['UNBAN_CHALLENGES'][42] = {'existing': True}
        calls = []

        async def member(cid, uid):
            if len(calls) < 2:
                self.assertEqual(ns['config']['trusted'], [])
                ns['purge_ban_records'].assert_not_called()
                ns['settings'].save.assert_not_called()
                ns['save_state'].assert_not_called()
                timer.cancel.assert_not_called()
                self.assertIn('-1001:42', ns['pending'])
            calls.append(cid)
            return NS(status='left')

        bot.get_chat_member.side_effect = member
        result = await ns['whitelist_user'](bot, 42)
        self.assertEqual(len(calls), 4)  # two action checks, then two final refresh reads
        self.assertTrue(result.state_committed)
        self.assertTrue(result.as_dict()['state_committed'])
        ns['purge_ban_records'].assert_called_once_with(42)
        self.assertEqual(ns['config']['trusted'], [42])
        self.assertNotIn('42', ns['FAST_TRACK'])
        self.assertNotIn(42, ns['UNBAN_CHALLENGES'])
        self.assertNotIn('-1001:42', ns['pending'])
        timer.cancel.assert_called_once()
        ns['save_state'].assert_called_once()

    async def test_partial_failure_preserves_lists_challenge_pending_and_timer(self):
        ns, bot = action_fixture()
        ns['pending']['-1001:42'] = {'deadline': 999999}
        ns['UNBAN_CHALLENGES'][42] = {'existing': True}
        ns['FAST_TRACK']['42'] = 'existing exemption'
        timer = ns['timers']['-1001:42'] = Mock()
        bot.get_chat_member.side_effect = [NS(status='left'), NS(status='kicked')]
        result = await ns['whitelist_user'](bot, 42)
        self.assertFalse(result.state_committed)
        self.assertEqual(int(result), 1)
        self.assertEqual(bot.unban_chat_member.await_count, 2)
        for name in ('purge_ban_records', 'save_state', 'atomic_write'):
            ns[name].assert_not_called()
        ns['settings'].save.assert_not_called()
        ns['fast_track'].remove.assert_not_called()
        self.assertIn('-1001:42', ns['pending'])
        self.assertIn(42, ns['UNBAN_CHALLENGES'])
        self.assertEqual(ns['FAST_TRACK']['42'], 'existing exemption')
        self.assertEqual(ns['config']['trusted'], [])
        timer.cancel.assert_not_called()
        self.assertIn('未全部确认', ns['record_audit'].call_args.args[4])

    async def test_empty_targets_does_not_grant_trust_or_leave_new_suppression(self):
        ns, bot = action_fixture()
        ns['group_control'].states = {}
        result = await ns['unban_user_everywhere'](bot, 42)
        self.assertFalse(result.state_committed)
        self.assertNotIn(42, ns['RECENTLY_UNBANNED'])
        self.assertEqual(ns['config']['trusted'], [])
        ns['purge_ban_records'].assert_not_called()
        bot.unban_chat_member.assert_not_awaited()

    async def test_cancellation_does_not_commit_and_restores_prior_suppression(self):
        for previous in (None, 123.0):
            ns, bot = action_fixture()
            if previous is not None:
                ns['RECENTLY_UNBANNED'][42] = previous
            bot.unban_chat_member.side_effect = asyncio.CancelledError
            with self.assertRaises(asyncio.CancelledError):
                await ns['unban_user_everywhere'](bot, 42)
            self.assertEqual(ns['RECENTLY_UNBANNED'].get(42), previous)
            ns['purge_ban_records'].assert_not_called()
            self.assertEqual(ns['config']['trusted'], [])

    async def test_local_write_error_preserves_remote_receipt_and_does_not_claim_rollback(self):
        ns, bot = action_fixture()
        bot.get_chat_member.return_value = NS(status='left')
        ns['settings'].save.side_effect = OSError('PRIVATE_DISK_ERROR')
        ns['observability'] = NS(emit=Mock())
        with self.assertRaises(OSError):
            await ns['unban_user_everywhere'](bot, 42, send_log=False)
        ns['record_audit'].assert_awaited_once()
        receipt = ns['record_audit'].call_args.kwargs['action_receipt']
        self.assertEqual(int(receipt), 2)
        self.assertFalse(receipt.state_committed)
        self.assertIn('可能部分变化', ns['record_audit'].call_args.args[4])
        ns['observability'].emit.assert_any_call('action', 'unban_state_commit', 'failed',
                                                user_id=42, error_type='OSError')


class CommandReliabilityTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, *, committed=False, private=False):
        receipt = ActionResult('unban', [dict(chat_id=-1001, title='Fixture',
                                             status='confirmed' if committed else 'unknown')])
        receipt.state_committed = committed
        chat = NS(id=99 if private else -1001, type='private' if private else 'supergroup',
                  title='Fixture', send_message=AsyncMock())
        msg = NS(chat=chat, sender_chat=None, reply_to_message=None, delete=AsyncMock(),
                 reply_text=AsyncMock(side_effect=RuntimeError('original command deleted')))
        actor = NS(id=99, full_name='Fixture Actor', mention_html=lambda: '<b>Fixture Actor</b>')
        update = NS(effective_message=msg, effective_chat=chat, effective_user=actor)
        ns = dict(re=re, Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  _html=html, asyncio=asyncio, USER_INFO_CACHE={},
                  config={'admin_tg_id': 99}, is_manager=AsyncMock(return_value=True),
                  unban_user_everywhere=AsyncMock(return_value=receipt),
                  blacklist_user=AsyncMock(return_value=receipt), record_audit=AsyncMock(),
                  reply_action_receipt=AsyncMock(), admin_cmd_reply=AsyncMock(),
                  user_profile_link=lambda uid, username='', name='': (
                      f"<a href='https://t.me/{username or uid}'>{name or uid}</a>"),
                  observability=NS(emit=Mock()), logger=Mock())
        load(ns, 'cmd_unban', 'cmd_ban', '_is_placeholder_name', '_display_identity',
             'resolve_target_identity')
        return ns, update, NS(bot=object(), args=['42']), receipt

    async def test_deleted_unban_command_never_uses_reply_text_and_audit_is_awaited(self):
        ns, update, context, receipt = self.fixture(committed=True)
        await ns['cmd_unban'](update, context)
        update.effective_message.reply_text.assert_not_awaited()
        ns['record_audit'].assert_awaited_once()
        self.assertIs(ns['record_audit'].call_args.kwargs['action_receipt'], receipt)
        ns['reply_action_receipt'].assert_awaited_once_with(
            update.effective_message, receipt, diagnostic_stage='unban_action_receipt')
        self.assertIn('加白、清两库', ns['admin_cmd_reply'].call_args.args[1])

    async def test_unconfirmed_unban_never_claims_local_lists_changed(self):
        ns, update, context, receipt = self.fixture()
        await ns['cmd_unban'](update, context)
        self.assertIn('未全部确认', ns['record_audit'].call_args.args[4])
        self.assertIn('本地黑名单与信任状态未变', ns['admin_cmd_reply'].call_args.args[1])
        self.assertNotIn('已将', ns['admin_cmd_reply'].call_args.args[1])

    async def test_sender_chat_and_unauthorized_actor_cannot_unban(self):
        for anonymous in (False, True):
            ns, update, context, receipt = self.fixture()
            ns['is_manager'].return_value = anonymous
            update.effective_message.sender_chat = NS(id=-1009) if anonymous else None
            await ns['cmd_unban'](update, context)
            ns['unban_user_everywhere'].assert_not_awaited()
            ns['record_audit'].assert_not_awaited()

    async def test_invalid_argument_never_falls_back_to_reply_target(self):
        for raw in ('0', '-42', '４２', '42x', '1' * 16):
            ns, update, context, receipt = self.fixture()
            context.args = [raw]
            update.effective_message.reply_to_message = NS(from_user=NS(id=43), sender_chat=None)
            await ns['cmd_unban'](update, context)
            ns['unban_user_everywhere'].assert_not_awaited()

    async def test_reply_target_is_not_actor_and_channel_reply_is_rejected(self):
        ns, update, context, receipt = self.fixture()
        context.args = []
        update.effective_message.reply_to_message = NS(from_user=NS(id=43), sender_chat=None)
        await ns['cmd_unban'](update, context)
        self.assertEqual(ns['unban_user_everywhere'].call_args.args[1], 43)
        ns, update, context, receipt = self.fixture()
        context.args = []
        update.effective_message.reply_to_message = NS(from_user=NS(id=43), sender_chat=NS(id=-1009))
        await ns['cmd_unban'](update, context)
        ns['unban_user_everywhere'].assert_not_awaited()

    async def test_private_unban_keeps_reply_and_command_lifecycle(self):
        ns, update, context, receipt = self.fixture(private=True)
        await ns['cmd_unban'](update, context)
        self.assertFalse(ns['admin_cmd_reply'].call_args.kwargs['delete_command'])
        self.assertFalse(ns['admin_cmd_reply'].call_args.kwargs['delete_reply'])

    async def test_ban_full_receipt_precedes_failing_short_reply(self):
        ns, update, context, receipt = self.fixture()
        calls = []
        async def detailed(*args, **kwargs):
            calls.append('detail')
        async def short(*args, **kwargs):
            calls.append('short')
            raise RuntimeError('delivery unavailable')
        ns['reply_action_receipt'].side_effect = detailed
        ns['admin_cmd_reply'].side_effect = short
        with self.assertRaises(RuntimeError):
            await ns['cmd_ban'](update, context)
        ns['blacklist_user'].assert_awaited_once()
        self.assertEqual(calls, ['detail', 'short'])

    async def test_short_reply_helper_can_send_without_original_or_private_cleanup(self):
        ns, update, context, receipt = self.fixture(private=True)
        ns.update(NOTICE_TTL=120, notice_cleanup=NS(is_record_chat=lambda chat: False),
                  spawn=Mock(), delete_later=AsyncMock())
        load(ns, 'admin_cmd_reply')
        await ns['admin_cmd_reply'](update.effective_message, 'safe result',
                                   delete_command=False, delete_reply=False,
                                   diagnostic_stage='unban_command_reply')
        update.effective_chat.send_message.assert_awaited_once()
        update.effective_message.reply_text.assert_not_awaited()
        ns['spawn'].assert_not_called()

    async def test_record_audit_catches_failure_before_telegram_send_without_blocking_action(self):
        ns = dict(send_audit_log=AsyncMock(side_effect=RuntimeError('PRIVATE_AUDIT_FAILURE')),
                  _user_stub=lambda uid: NS(id=uid), logger=Mock(), observability=NS(emit=Mock()))
        load(ns, 'record_audit')
        await ns['record_audit'](object(), 42, 'fixture', 'fixture', 'fixture')
        ns['observability'].emit.assert_called_once_with('audit', 'evidence', 'failed',
                                                       error_type='RuntimeError')

    async def test_quick_unban_awaits_audit_and_uses_unconfirmed_text_when_commit_held(self):
        ns, update, context, receipt = self.fixture()
        actor = update.effective_user
        query = NS(data='quick_unban_-1001_42', from_user=actor,
                   answer=AsyncMock(), edit_message_text=AsyncMock(), message=update.effective_message)
        update.effective_message.edit_text = AsyncMock()
        update.callback_query = query
        ns.update(pending={},)
        load(ns, 'quick_unban_callback')
        await ns['quick_unban_callback'](update, context)
        ns['record_audit'].assert_awaited_once()
        self.assertIn('未全部确认', ns['record_audit'].call_args.args[4])
        self.assertTrue(ns['reply_action_receipt'].call_args.kwargs['edit_existing'])
        self.assertIs(ns['record_audit'].call_args.kwargs['action_receipt'], receipt)
        for invalid in ('quick_unban_-1001_42_extra', 'quick_unban_99_42', 'quick_unban_-1001_0'):
            ns['unban_user_everywhere'].reset_mock()
            query.data = invalid
            await ns['quick_unban_callback'](update, context)
            ns['unban_user_everywhere'].assert_not_awaited()

    async def test_moderation_card_receipt_edits_existing_card_with_explicit_status_heading(self):
        message = NS(chat=NS(id=-1001, send_message=AsyncMock()),
                     edit_text=AsyncMock(), reply_text=AsyncMock())
        ns = dict(logger=Mock(), observability=NS(emit=Mock()), get_chat_link=lambda cid: None)
        load(ns, 'reply_action_receipt')
        result = ActionResult('ban', [dict(chat_id=-1001, title='Fixture', status='confirmed')])
        await ns['reply_action_receipt'](message, result, edit_existing=True,
                                         prefix='<b>Operation complete.</b>')
        message.edit_text.assert_awaited_once()
        edited = message.edit_text.call_args.args[0]
        self.assertIn('Operation complete.', edited)
        self.assertIn('群名 ｜ 当前状态', edited)
        self.assertNotIn('操作结果', edited)
        message.chat.send_message.assert_not_awaited()


class CommandTraceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.addCleanup(self.tmp.cleanup)
        self.previous = obs._store
        obs._store = self.store = obs.Store(self.tmp.name)

    async def asyncTearDown(self):
        if self.store.flush_task:
            self.store.flush_task.cancel()
            await asyncio.gather(self.store.flush_task, return_exceptions=True)
        obs._store = self.previous

    async def test_command_trace_records_completion_failure_and_cancellation_without_payload(self):
        for outcome in ('ok', 'fail', 'cancel'):
            seen = []
            async def handler(update, context):
                seen.append(obs.current_id())
                obs.emit('command', 'unban_target', 'id_argument', user_id=4242420001,
                         actor_id=99, chat_id=99, command='/unban 4242420001')
                if outcome == 'fail':
                    raise RuntimeError('PRIVATE_ERROR_TEXT')
                if outcome == 'cancel':
                    raise asyncio.CancelledError
                return 7
            wrapped = obs.command_entry(handler, 'cmd_unban')
            update = NS(update_id=10, effective_chat=NS(id=99, type='private'),
                        effective_user=NS(id=99), effective_message=NS(message_id=8,
                        text='/unban 4242420001 PRIVATE_BODY'))
            if outcome == 'ok':
                self.assertEqual(await wrapped(update, None), 7)
            else:
                with self.assertRaises(RuntimeError if outcome == 'fail' else asyncio.CancelledError):
                    await wrapped(update, None)
            data = self.store.detail(seen[0])
            serialized = json.dumps(data)
            self.assertNotIn('4242420001', serialized)
            self.assertNotIn('PRIVATE_', serialized)
            events = [event for event in data['events'] if event['stage'] == 'cmd_unban']
            self.assertEqual(events[-1]['status'], {'ok': 'returned', 'fail': 'failed', 'cancel': 'cancelled'}[outcome])
            self.assertIsNone(obs.current_id())

    def test_command_and_callback_wrappers_are_applied_before_registration(self):
        source = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertIn("'quick_unban_callback', 'mgr_risk_callback'", source)
        self.assertLess(source.index('observability.command_entry('), source.index('def register_handlers('))


class WebUnbanTests(unittest.IsolatedAsyncioTestCase):
    async def test_web_record_removed_and_ok_follow_local_commit_not_integer_count(self):
        for committed in (False, True):
            result = ActionResult('unban', [dict(chat_id=-1001, status='confirmed')])
            result.state_committed = committed
            ns = dict(is_authed=lambda request: True, logger=Mock(),
                      web=NS(json_response=lambda body, **kwargs: NS(body=body, **kwargs)),
                      bot_app=NS(running=True, bot=object()), group_control=NS(states={'-1001': {}}),
                      unban_user_everywhere=AsyncMock(return_value=result))
            load(ns, 'handle_blacklist_remove')
            response = await ns['handle_blacklist_remove'](NS(post=AsyncMock(return_value={'user_id': '42'})))
            self.assertIs(response.body['ok'], committed)
            self.assertIs(response.body['record_removed'], committed)
            self.assertIs(response.body['receipt']['state_committed'], committed)


if __name__ == '__main__':
    unittest.main()
