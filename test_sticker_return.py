import ast
import asyncio
import html
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock


class Stop(Exception):
    pass


class StickerReturnTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tree = ast.parse(Path(__file__).with_name('app.py').read_text())
        names = {'execute_verified_unban', 'sticker_return_gate', 'send_sticker_return_reminder'}
        nodes = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name in names]
        self.user = NS(id=123)
        self.chat = NS(id=-1001, title='原群', username='original_group', permissions=object())
        self.bot = NS(get_chat=AsyncMock(return_value=self.chat),
                      restrict_chat_member=AsyncMock(), send_message=AsyncMock())
        self.rec = {'deadline': time.time() + 60, 'text': '证据'}
        self.tasks = []
        def spawn(coro):
            task = asyncio.create_task(coro)
            self.tasks.append(task)
            return task
        self.ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object), time=time,
            pending={'-1001:123': self.rec}, moderation_lock=lambda *a: asyncio.Lock(),
            ChatPermissions=lambda **kw: kw, save_state=Mock(), UNBAN_CHALLENGES={},
            schedule_ban=Mock(), logger=Mock(), _html=html,
            InlineKeyboardButton=lambda *a, **kw: kw, InlineKeyboardMarkup=lambda x: x,
            timers={}, remove_banned_user=Mock(), record_stat=Mock(), spawn=spawn,
            send_audit_log=AsyncMock(), ApplicationHandlerStop=Stop, _finalize_ban=AsyncMock(),
            unban_user_everywhere=AsyncMock())
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<sticker>', 'exec'), self.ns)

    async def asyncTearDown(self):
        if self.tasks:
            await asyncio.gather(*self.tasks)

    async def start(self):
        return await self.ns['execute_verified_unban'](self.bot, -1001, self.user)

    async def message(self, cid=-1001, sticker=True):
        msg = NS(sticker=object() if sticker else None, delete=AsyncMock())
        update = NS(effective_user=self.user, effective_chat=NS(id=cid), effective_message=msg)
        try:
            await self.ns['sticker_return_gate'](update, NS(bot=self.bot))
        except Stop:
            pass
        return msg

    async def test_start_link_permissions_and_no_deadline_reset(self):
        self.assertTrue((await self.start())[0])
        deadline = self.rec['deadline']
        self.assertAlmostEqual(deadline - time.time(), 120, delta=1)
        self.assertEqual(self.rec['return_url'], 'https://t.me/original_group')
        perms = self.bot.restrict_chat_member.call_args.args[2]
        self.assertFalse(perms['can_send_messages'])
        self.assertTrue(perms['can_send_other_messages'])
        self.assertTrue((await self.start())[0])
        self.assertEqual(self.rec['deadline'], deadline)
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_wrong_group_and_non_sticker_cannot_pass(self):
        await self.start()
        await self.message(cid=-1002)
        msg = await self.message(sticker=False)
        msg.delete.assert_awaited_once()
        self.assertIn('-1001:123', self.ns['pending'])

    async def test_sticker_restores_original_group(self):
        await self.start()
        await self.message()
        self.assertNotIn('-1001:123', self.ns['pending'])
        self.assertEqual(self.bot.restrict_chat_member.call_args.args[:2], (-1001, 123))
        self.assertIs(self.bot.restrict_chat_member.call_args.args[2], self.chat.permissions)

    async def test_late_sticker_calls_timeout_instead(self):
        await self.start()
        self.rec['deadline'] = time.time() - 1
        await self.message()
        self.ns['_finalize_ban'].assert_awaited_once_with(self.bot, -1001, 123)
        self.assertIn('-1001:123', self.ns['pending'])

    async def test_no_group_link_or_permissions_failure_retains_pending(self):
        self.chat.username = None
        self.assertFalse((await self.start())[0])
        self.assertNotIn('stage', self.rec)
        self.chat.username = 'original_group'
        self.bot.restrict_chat_member.side_effect = RuntimeError('permission denied')
        self.assertFalse((await self.start())[0])
        self.assertNotIn('stage', self.rec)

    async def test_restored_timer_reminds_then_expires_without_reset(self):
        await self.start()
        tree = ast.parse(Path(__file__).with_name('app.py').read_text())
        node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'schedule_ban')
        clock = [1000.0]
        self.rec.update(deadline=1120.0, reminder_at=1060.0)
        async def sleep(seconds):
            clock[0] += seconds
        self.ns['time'] = NS(time=lambda: clock[0])
        self.ns['asyncio'] = NS(sleep=sleep)
        self.ns['send_sticker_return_reminder'] = AsyncMock()
        self.ns['finalize_ban'] = AsyncMock()
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<timer>', 'exec'), self.ns)
        self.ns['schedule_ban'](self.bot, -1001, 123, 120)
        await self.tasks[-1]
        self.assertEqual(clock[0], 1120.0)
        self.ns['send_sticker_return_reminder'].assert_awaited_once()
        self.ns['finalize_ban'].assert_awaited_once_with(self.bot, -1001, 123)
        self.assertTrue(self.rec['reminded'])

    async def test_second_reminder_uses_original_link(self):
        await self.start()
        await self.ns['send_sticker_return_reminder'](self.bot, -1001, 123, self.rec, second=True)
        self.assertEqual(self.bot.send_message.await_count, 2)
        self.assertIn('回群验证提醒', self.bot.send_message.call_args.args[1])
        self.assertNotIn('表情', self.bot.send_message.call_args.args[1])
