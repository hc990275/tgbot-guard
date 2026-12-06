"""Known-message purge, independent API receipts and /ban authorization."""
import ast
import asyncio
from collections import deque
from datetime import datetime, timezone
import html
from pathlib import Path
import re
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock

from action_result import ActionResult
from message_cleanup import cleanup_messages
from observability import Store

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def load(ns, name):
    node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<cleanup>', 'exec'), ns)


class MessageCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_input_has_no_api_calls_or_false_full_cleanup(self):
        bot = NS(delete_messages=AsyncMock())
        result = await cleanup_messages(bot, -1001, [])
        self.assertEqual(result, dict(known=0, accepted=0, failed=0, unknown=0))
        bot.delete_messages.assert_not_awaited()

    async def test_batches_are_deduplicated_valid_ids_at_most_100(self):
        bot = NS(delete_messages=AsyncMock(return_value=True))
        result = await cleanup_messages(bot, -1001, list(range(1, 252)) + [1, 1, 0, -3, True, '4'])
        self.assertEqual(result, dict(known=251, accepted=251, failed=0, unknown=0))
        self.assertEqual([len(call.args[1]) for call in bot.delete_messages.call_args_list], [100, 100, 51])

    async def test_false_and_explicit_errors_are_not_accepted(self):
        bot = NS(delete_messages=AsyncMock(side_effect=[True, False, RuntimeError('private body')]))
        result = await cleanup_messages(bot, -1001, range(1, 202))
        self.assertEqual((result['accepted'], result['failed']), (100, 101))
        self.assertNotIn('private body', str(result))

    async def test_permission_or_rate_limit_rejection_does_not_fan_out(self):
        for name in ('Forbidden', 'RetryAfter'):
            error = type(name, (Exception,), {})('private body')
            bot = NS(delete_messages=AsyncMock(side_effect=error))
            result = await cleanup_messages(bot, -1001, range(1, 202))
            bot.delete_messages.assert_awaited_once()
            self.assertEqual((result['failed'], result['unknown']), (100, 101))

    async def test_network_timeout_remains_unknown_no_blind_retry(self):
        bot = NS(delete_messages=AsyncMock(side_effect=TimeoutError('private body')))
        result = await cleanup_messages(bot, -1001, range(1, 102))
        self.assertEqual((result['accepted'], result['failed'], result['unknown']), (0, 0, 101))
        bot.delete_messages.assert_awaited_once()

    async def test_total_timeout_is_bounded_and_preserves_earlier_batch(self):
        release = asyncio.Event()
        async def delete(cid, ids):
            if ids[0] > 100:
                await release.wait()
            return True
        bot = NS(delete_messages=delete)
        result = await cleanup_messages(bot, -1001, range(1, 202), timeout=.02)
        self.assertEqual((result['accepted'], result['unknown']), (100, 101))
        self.assertEqual(result['error_type'], 'TimeoutError')

    async def test_cancellation_propagates_without_swallowing(self):
        bot = NS(delete_messages=AsyncMock(side_effect=asyncio.CancelledError()))
        with self.assertRaises(asyncio.CancelledError):
            await cleanup_messages(bot, -1001, [1])

    async def test_purge_uses_trace_and_owned_history_not_other_user_or_ancient(self):
        bot = NS(delete_messages=AsyncMock(return_value=True))
        ns = dict(time=time, trace_store=NS(message_ids=Mock(return_value=[10, 11])),
                  USER_CHAT_HISTORY={'-1001_42': deque([
                      dict(message_id=10, sent_ts=time.time()), dict(message_id=12, ts=time.time()),
                      dict(message_id=13, sent_ts=time.time()-49*3600), dict(message_id='bad', ts=time.time())]),
                      '-1001_43': [dict(message_id=99, ts=time.time())]})
        load(ns, 'purge_user_messages')
        result = await ns['purge_user_messages'](bot, -1001, 42)
        bot.delete_messages.assert_awaited_once_with(-1001, [10, 11, 12])
        self.assertEqual(result['known'], 3)

    def test_receipt_keeps_ban_and_deletion_distinct(self):
        result = ActionResult('ban', [dict(chat_id=-1001, title='fixture', status='confirmed',
            revoke_messages='accepted', cleanup=dict(known=3, accepted=1, failed=2, unknown=0))])
        self.assertEqual(result, 1)
        self.assertIn('失败 2', result.summary())
        self.assertNotIn('已全部删除', result.summary())

    def test_large_cleanup_receipt_keeps_every_chat_and_escapes_html(self):
        from notification_format import action_result
        result = ActionResult('ban', [dict(chat_id=-1000-i, title=f'目标{i:03d}' + '<群&😀>' * 20, status='confirmed',
            revoke_messages='accepted', cleanup=dict(known=100+i, accepted=100+i, failed=0, unknown=0))
            for i in range(150)])
        chunks = action_result(result)
        joined = '\n'.join(chunks)
        self.assertGreater(len(chunks), 1)
        self.assertNotIn('<群', joined)
        for row in result.rows:
            self.assertEqual(joined.count(f'目标{abs(row["chat_id"])-1000:03d}'), 1)
            self.assertNotIn(str(row['chat_id']), joined)
            self.assertNotIn(f"已知 {row['cleanup']['known']} 条", joined)
        self.assertNotIn('全消息撤回请求', joined)
        self.assertIn('expandable', joined)
        from html.parser import HTMLParser
        class Plain(HTMLParser):
            def __init__(self):
                super().__init__()
                self.text = ''
            def handle_data(self, data):
                self.text += data
        for chunk in chunks:
            parser = Plain()
            parser.feed(chunk)
            self.assertLess(len(parser.text.encode('utf-16-le')) // 2, 4096)

    def test_compact_receipt_hides_counts_and_links_names_without_chat_ids(self):
        from notification_format import action_result, action_result_embedded
        result = ActionResult('ban', [
            dict(chat_id=-1001, title='甲群', status='confirmed', revoke_messages='accepted'),
            dict(chat_id=-1002, title='乙群', status='unknown', stage='ban_verify'),
        ], notes=['内部执行说明不展示'])
        link = lambda cid: f'https://t.me/c/{abs(cid)}/999999999'
        chunks = action_result(result, chat_link=link)
        self.assertTrue(action_result_embedded(result, chat_link=link))
        rendered = '\n'.join(chunks)
        self.assertIn('<blockquote expandable>', rendered)
        self.assertIn('<a href="https://t.me/c/1001/999999999">甲群</a>', rendered)
        self.assertIn('封禁目标群组：2 个\n群名 ｜ 当前状态', rendered)
        self.assertIn('>甲群</a>：未确认', rendered)
        self.assertIn('>乙群</a>：未确认', rendered)
        self.assertNotIn('操作结果', rendered)
        self.assertNotIn('-1001', rendered)
        self.assertNotIn('内部执行说明', rendered)
        self.assertNotIn('ban_verify', rendered)

    def test_large_receipt_is_not_embedded_as_partial_audit_detail(self):
        from notification_format import action_result_embedded
        result = ActionResult('ban', [dict(chat_id=-1000-i, title='群名' * 80,
                                           status='unknown') for i in range(20)])
        self.assertFalse(action_result_embedded(result))

    def test_compact_states_preserve_uncertainty_and_escape_untrusted_values(self):
        from notification_format import action_result
        statuses = ['confirmed', 'accepted', 'failed', 'unknown', 'skipped']
        result = ActionResult('ban', [dict(chat_id=-1000-i, title=f'群{i}', status=status)
                                      for i, status in enumerate(statuses)])
        text = '\n'.join(action_result(result, chat_link=lambda cid: 'javascript:alert(1)'))
        for expected in ('群0：未确认', '群1：未确认', '群2：未确认', '群3：未确认',
                         '群4：未确认（未记录排除原因）'):
            self.assertIn(expected, text)
        self.assertNotIn('操作结果', text)
        self.assertNotIn('跳过', text)
        self.assertNotIn('href=', text)
        result = ActionResult('unban', [dict(chat_id=-1001, title='-1001', status='confirmed')])
        text = '\n'.join(action_result(result))
        self.assertIn('解封结果', text)
        self.assertIn('群名未获取：未确认', text)
        self.assertNotIn('-1001', text)


class SenderProvenanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp/opencode')
        self.store = Store(self.tmp.name, clock=lambda: 1000)

    async def asyncTearDown(self):
        if self.store.flush_task:
            self.store.flush_task.cancel()
            await asyncio.gather(self.store.flush_task, return_exceptions=True)
        self.tmp.cleanup()

    def update(self, number=1, *, kind='message', user=42, bot=False, sender_chat=None, service=False):
        msg = NS(message_id=number, chat=NS(id=-1001, type='supergroup'),
                 from_user=NS(id=user, is_bot=bot), sender_chat=sender_chat,
                 new_chat_members=[NS(id=43)] if service else [], left_chat_member=None)
        return NS(update_id=number, effective_message=msg, effective_chat=msg.chat,
                  effective_user=NS(id=99 if kind == 'callback' else user),
                  message=msg if kind == 'message' else None,
                  edited_message=msg if kind == 'edit' else None)

    async def test_authored_new_and_edited_messages_are_indexed_and_deduplicated(self):
        self.store.receive(self.update())
        self.store.receive(self.update(2, kind='edit'))
        self.store.receive(self.update(3, user=43))
        self.assertEqual(self.store.message_ids(-1001, 42), [1, 2])
        self.assertEqual(self.store.message_ids(-1002, 42), [])

    async def test_callbacks_services_bots_channels_and_legacy_rows_are_never_attributed(self):
        for number, kwargs in enumerate([dict(kind='callback'), dict(service=True), dict(bot=True),
                                          dict(sender_chat=NS(id=-1009))], 1):
            self.store.receive(self.update(number, **kwargs))
        self.store.traces['old'] = dict(chat_id=-1001, user_id=42, message_id=99, received_at=1000)
        self.assertEqual(self.store.message_ids(-1001, 42), [])
        self.assertEqual(self.store.message_ids(-1001, 99), [])

    async def test_persisted_metadata_survives_restart_without_message_bodies(self):
        self.store.receive(self.update())
        self.store.flush()
        recovered = Store(self.tmp.name, clock=lambda: 1000)
        self.assertEqual(recovered.message_ids(-1001, 42), [1])
        self.assertEqual(set(next(iter(recovered.traces.values()))) & {'text', 'caption'}, set())

    async def test_expired_trace_id_not_used_even_before_pruning(self):
        key = self.store.receive(self.update())
        self.store.traces[key]['received_at'] = -100000
        self.assertEqual(self.store.message_ids(-1001, 42), [])

    async def test_old_message_recently_edited_does_not_poison_delete_batch(self):
        update = self.update(kind='edit')
        update.effective_message.date = datetime.fromtimestamp(1000-49*3600, timezone.utc)
        self.store.receive(update)
        self.store.receive(self.update(2))
        self.assertEqual(self.store.message_ids(-1001, 42), [2])


class BanCommandTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, args=None, *, allowed=True, private=False, reply=True):
        target = NS(id=42)
        replied = NS(from_user=target, sender_chat=None, delete=AsyncMock(return_value=True)) if reply else None
        msg = NS(reply_to_message=replied, sender_chat=None)
        chat = NS(id=99 if private else -1001, type='private' if private else 'supergroup', title='fixture')
        ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object), re=re, logger=Mock(),
                  _html=__import__('html'), asyncio=asyncio, USER_INFO_CACHE={},
                  resolve_target_identity=AsyncMock(return_value=('Fixture', '@fixture')),
                  is_manager=AsyncMock(return_value=allowed), blacklist_user=AsyncMock(return_value=ActionResult('ban')),
                  user_profile_link=lambda uid, username='', name='': (
                      f"<a href='https://t.me/{username or uid}'>{name or uid}</a>"),
                  admin_cmd_reply=AsyncMock(), reply_action_receipt=AsyncMock())
        load(ns, 'cmd_ban')
        update = NS(effective_message=msg, effective_user=NS(id=99), effective_chat=chat)
        context = NS(args=args or [], bot=object())
        return ns, update, context

    async def test_reply_ban_deletes_target_then_uses_same_blacklist_flow(self):
        ns, update, context = self.fixture()
        await ns['cmd_ban'](update, context)
        update.effective_message.reply_to_message.delete.assert_awaited_once()
        self.assertEqual(ns['blacklist_user'].call_args.args, (context.bot, 42))
        ns['reply_action_receipt'].assert_awaited_once()

    async def test_numeric_ban_does_not_delete_reply_from_other_user(self):
        ns, update, context = self.fixture(['43'])
        await ns['cmd_ban'](update, context)
        update.effective_message.reply_to_message.delete.assert_not_awaited()
        self.assertEqual(ns['blacklist_user'].call_args.args[1], 43)

    async def test_no_permission_does_not_mutate_lists_or_delete_target(self):
        ns, update, context = self.fixture(allowed=False)
        await ns['cmd_ban'](update, context)
        ns['blacklist_user'].assert_not_awaited()
        update.effective_message.reply_to_message.delete.assert_not_awaited()

    async def test_invalid_id_does_not_fall_back_to_reply(self):
        for raw in ('0', '-1', '@someone', 'bad', '99999999999999999999'):
            ns, update, context = self.fixture([raw])
            await ns['cmd_ban'](update, context)
            ns['blacklist_user'].assert_not_awaited()

    async def test_no_target_returns_usage(self):
        ns, update, context = self.fixture(reply=False)
        await ns['cmd_ban'](update, context)
        ns['blacklist_user'].assert_not_awaited()
        self.assertIn('/ban', ns['admin_cmd_reply'].call_args.args[1])

    async def test_anonymous_or_channel_sender_is_rejected(self):
        ns, update, context = self.fixture()
        update.effective_message.sender_chat = NS(id=-1002)
        await ns['cmd_ban'](update, context)
        ns['blacklist_user'].assert_not_awaited()

    async def test_channel_reply_cannot_target_compatibility_user(self):
        ns, update, context = self.fixture()
        update.effective_message.reply_to_message.sender_chat = NS(id=-1002)
        await ns['cmd_ban'](update, context)
        ns['blacklist_user'].assert_not_awaited()

    async def test_reply_delete_failure_still_blacklists_but_does_not_claim_deleted(self):
        ns, update, context = self.fixture()
        update.effective_message.reply_to_message.delete.return_value = False
        await ns['cmd_ban'](update, context)
        ns['blacklist_user'].assert_awaited_once()
        update.effective_message.reply_to_message.delete.assert_awaited_once()
        text = ns['admin_cmd_reply'].call_args.args[1]
        self.assertNotIn('已删除', text)
        self.assertNotIn('全部消息撤回', text)
        self.assertNotIn('补删', text)
        ns['reply_action_receipt'].assert_awaited_once()

    async def test_private_ban_keeps_admin_command(self):
        ns, update, context = self.fixture(['42'], private=True, reply=False)
        await ns['cmd_ban'](update, context)
        self.assertFalse(ns['admin_cmd_reply'].call_args.kwargs['delete_command'])

    def test_menu_drops_retired_spam_command(self):
        source = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertIsNone(re.search(r'/check(?![_a-zA-Z])', source))
        self.assertNotIn('BotCommand("spam"', source)
        self.assertNotIn('BotCommand("query"', source)
        self.assertIn('CommandHandler("ban", cmd_ban)', source)
