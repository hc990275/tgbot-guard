"""「瞅瞅」：唯一管理查询入口的严格匹配、四按钮与处罚门槛。"""
import ast
import asyncio
import re
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

SOURCE = Path(__file__).with_name('app.py').read_text('utf-8')
TREE = ast.parse(SOURCE)


class Stop(Exception):
    pass


def load(ns, *names):
    nodes = [node for node in TREE.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(nodes) == len(names), (names, [getattr(n, 'name', '?') for n in nodes])
    constants = [node for node in TREE.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == 'LOOK_LOOK_PATTERN'
                         for target in node.targets)]
    exec(compile(ast.Module(body=constants + nodes, type_ignores=[]), '<look-look>', 'exec'), ns)
    return ns


def handler_ns(check=None, manager=True, admin_id=99):
    return dict(
        re=re, ApplicationHandlerStop=Stop, config={'admin_tg_id': admin_id},
        Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
        is_manager=AsyncMock(return_value=manager),
        admin_cmd_reply=AsyncMock(),
        check_command_slots=asyncio.Semaphore(4),
        cmd_check_user=check or AsyncMock(),
        logger=Mock())


def update(text='瞅瞅', user_id=99, chat_type='supergroup', reply=None):
    return NS(effective_message=NS(text=text, reply_to_message=reply, sender_chat=None),
              effective_user=NS(id=user_id),
              effective_chat=NS(id=-1001, type=chat_type, title='测试群'))


class StrictMatchTests(unittest.IsolatedAsyncioTestCase):
    def ns(self, **kwargs):
        ns = handler_ns(**kwargs)
        load(ns, 'cmd_look_look')
        return ns

    async def run_look(self, ns, message):
        try:
            await ns['cmd_look_look'](message, NS(args=[], bot=object()))
        except Stop:
            return True
        return False

    async def test_reply_form_checks_the_replied_sender(self):
        ns = self.ns()
        reply = NS(from_user=NS(id=42), sender_chat=None)
        stopped = await self.run_look(ns, update('瞅瞅', reply=reply))
        self.assertTrue(stopped)
        kwargs = ns['cmd_check_user'].call_args.kwargs
        self.assertEqual(kwargs['target_id'], 42)
        self.assertIs(kwargs['replied_msg'], reply)

    async def test_id_form_uses_the_number(self):
        ns = self.ns()
        stopped = await self.run_look(ns, update('瞅瞅 4242420001'))
        self.assertTrue(stopped)
        self.assertEqual(ns['cmd_check_user'].call_args.kwargs['target_id'], 4242420001)
        self.assertIsNone(ns['cmd_check_user'].call_args.kwargs['replied_msg'])

    async def test_documented_strict_rejections(self):
        ns = self.ns()
        for text in ('瞅瞅下', '瞅瞅 123 456', '@瞅瞅', '瞅瞅啊',
                     '瞅瞅 1234567890123456', '看看 12345', '瞅'):
            with self.subTest(text=text):
                ns['cmd_check_user'].reset_mock()
                stopped = await self.run_look(ns, update(text))
                self.assertFalse(stopped, text)
                ns['cmd_check_user'].assert_not_called()

    async def test_group_member_can_also_use_look_look(self):
        ns = self.ns(manager=False)
        stopped = await self.run_look(ns, update('瞅瞅 4242420001', user_id=7))
        self.assertTrue(stopped)
        ns['admin_cmd_reply'].assert_not_awaited()
        self.assertEqual(ns['cmd_check_user'].call_args.kwargs['target_id'], 4242420001)

    async def test_private_non_admin_is_ignored(self):
        ns = self.ns(admin_id=99)
        stopped = await self.run_look(ns, update('瞅瞅 4242420001', user_id=7, chat_type='private'))
        self.assertFalse(stopped)
        ns['cmd_check_user'].assert_not_called()

    async def test_missing_target_shows_usage(self):
        ns = self.ns()
        stopped = await self.run_look(ns, update('瞅瞅'))
        self.assertTrue(stopped)
        self.assertIn('瞅瞅', ns['admin_cmd_reply'].call_args.args[1])
        ns['cmd_check_user'].assert_not_called()


class KeyboardTests(unittest.TestCase):
    def test_card_has_exactly_four_fixed_buttons(self):
        ns = dict(re=re, InlineKeyboardMarkup=InlineKeyboardMarkup,
                  InlineKeyboardButton=InlineKeyboardButton)
        load(ns, 'look_look_keyboard')
        markup = ns['look_look_keyboard'](42, -1001)
        calls = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertEqual(calls, ['mgr_ban:42:-1001', 'mgr_unblack:42:-1001',
                                 'mgr_unban:42:-1001', 'mgr_untrust:42:-1001'])
        legacy = ns['look_look_keyboard'](42)
        self.assertEqual(legacy.inline_keyboard[0][0].callback_data, 'mgr_ban:42')
        labels = [button.text for row in markup.inline_keyboard for button in row]
        for word in ('加黑', '移黑', '加白', '移白'):
            self.assertTrue(any(word in label for label in labels), word)

    def test_move_black_is_standalone_unban_without_whitelisting(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                  and n.name == 'mgr_risk_callback')
        src = ast.unparse(fn)
        self.assertIn("mgr_unblack", src)
        self.assertIn("add_to_trusted=False", src)


class AuditLabelTests(unittest.TestCase):
    def test_move_black_receipt_does_not_claim_permanent_whitelist(self):
        import notification_format
        moved = notification_format.audit_operation('已解封', '管理员移黑（只解封，不加白）')
        self.assertIn('移出黑名单', moved)
        self.assertNotIn('永久加白', moved)
        plain = notification_format.audit_operation('已解封', '管理员一键解封放行')
        self.assertIn('永久加白', plain)


class CallbackAuthTests(unittest.IsolatedAsyncioTestCase):
    def ns(self, manager):
        return dict(
            re=re, config={'admin_tg_id': 99}, InlineKeyboardButton=InlineKeyboardButton,
            Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
            is_manager=AsyncMock(return_value=manager),
            query_user_risk_profile=AsyncMock(return_value=('card', None)),
            blacklist_user=AsyncMock(return_value=1), record_audit=AsyncMock(),
            reply_action_receipt=AsyncMock(), resolve_target_identity=AsyncMock(return_value=('n', '@h')),
            unban_user_everywhere=AsyncMock(), settings=Mock(), atomic_write=Mock(),
            json=__import__('json'), logger=Mock())

    async def run_cb(self, ns, data, chat_type='supergroup'):
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == 'mgr_risk_callback')
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<mgr>', 'exec'), ns)
        query = NS(data=data, from_user=NS(id=7),
                   message=NS(chat=NS(id=-1001, type=chat_type, title='群'), chat_id=-1001),
                   answer=AsyncMock(), edit_message_text=AsyncMock())
        await ns['mgr_risk_callback'](NS(callback_query=query), NS(bot=object()))
        return query, ns

    async def test_group_admin_can_execute_all_four_buttons(self):
        for name in ('mgr_ban', 'mgr_unblack', 'mgr_unban', 'mgr_untrust'):
            with self.subTest(name=name):
                ns = self.ns(manager=True)
                query, ns = await self.run_cb(ns, f'{name}:42:-1001')
                self.assertFalse(any('⛔' in str(call) for call in query.answer.call_args_list))

    async def test_group_member_is_refused_without_side_effects(self):
        ns = self.ns(manager=False)
        query, ns = await self.run_cb(ns, 'mgr_ban:42:-1001')
        self.assertTrue(any('⛔' in str(call) for call in query.answer.call_args_list))
        ns['blacklist_user'].assert_not_awaited()
        ns['unban_user_everywhere'].assert_not_awaited()

    async def test_forwarded_card_cannot_be_reused_by_another_group_admin(self):
        ns = self.ns(manager=True)
        query, ns = await self.run_cb(ns, 'mgr_ban:42:-2002')
        self.assertTrue(any('⛔' in str(call) for call in query.answer.call_args_list))
        ns['blacklist_user'].assert_not_awaited()

    async def test_legacy_card_without_origin_is_superadmin_only(self):
        ns = self.ns(manager=True)
        query, ns = await self.run_cb(ns, 'mgr_ban:42')
        self.assertTrue(any('⛔' in str(call) for call in query.answer.call_args_list))
        ns['blacklist_user'].assert_not_awaited()


class RegistrationTests(unittest.TestCase):
    def test_old_query_entries_are_gone(self):
        self.assertNotIn('CommandHandler(["spam", "query"]', SOURCE)
        self.assertNotIn('cmd_stored_user_query', SOURCE)
        self.assertNotIn("Regex(r'^\\s*@查询", SOURCE)
        self.assertNotIn('fast_check_user', SOURCE)

    def test_look_look_is_registered(self):
        self.assertIn("filters.Regex(r'^\\s*瞅瞅(?:\\s+\\d+)?\\s*$')", SOURCE)
        self.assertIn('cmd_look_look = observability.message_entry(cmd_look_look', SOURCE)

    def test_old_text_query_triggers_are_removed(self):
        self.assertNotIn('target_query_id', SOURCE)
        self.assertNotIn('查下', SOURCE)
        self.assertNotIn('(?:/spam|/query|查询|查|风控查询)', SOURCE)


if __name__ == '__main__':
    unittest.main()
