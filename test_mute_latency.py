import ast
import asyncio
import time
import unittest
from pathlib import Path
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text())


class MuteLatencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_mute_commits_before_background_cleanup_and_notices(self):
        events = []
        async def restrict(*a, **kw):
            events.append('restrict')
            return True
        async def notice(*a):
            pass
        def spawn(coro):
            events.append('background')
            coro.close()
        ns = dict(time=time, datetime=datetime, timezone=timezone, timedelta=timedelta,
                  group_control=NS(active=AsyncMock(return_value=True)), pending={},
                  ChatPermissions=lambda **kw: kw, mute_permissions=lambda: {'can_send_messages': False},
                  MUTE_SECONDS=120, logger=Mock(),
                  USER_INFO_CACHE={}, CHAT_USERNAMES={}, record_stat=Mock(),
                  save_state=lambda: events.append('save'),
                  schedule_ban=lambda *a: events.append('timer'), spawn=spawn,
                  send_temporary_mute_notice=notice)
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_punish')
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<mute>', 'exec'), ns)
        msg = NS(delete=AsyncMock())
        user = NS(id=123, username='test', full_name='Test')
        chat = NS(id=-1001, username='group', title='Group')
        bot = NS(restrict_chat_member=AsyncMock(side_effect=restrict))
        await ns['_punish'](msg, user, chat, '命中杀神黑名单库', NS(bot=bot))
        self.assertEqual(events, ['restrict', 'save', 'timer', 'background'])
        msg.delete.assert_not_awaited()
        self.assertIn('-1001:123', ns['pending'])

    async def test_restriction_failure_never_schedules_unban_challenge(self):
        ns = dict(time=time, datetime=datetime, timezone=timezone, timedelta=timedelta,
                  group_control=NS(active=AsyncMock(return_value=True)), pending={},
                  ChatPermissions=lambda **kw: kw, mute_permissions=lambda: {'can_send_messages': False},
                  MUTE_SECONDS=120, logger=Mock(),
                  spawn=Mock())
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_punish')
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<mute>', 'exec'), ns)
        bot = NS(restrict_chat_member=AsyncMock(return_value=False))
        await ns['_punish'](None, NS(id=123), NS(id=-1001), '杀神', NS(bot=bot))
        self.assertEqual(ns['pending'], {})
        ns['spawn'].assert_not_called()

    async def test_background_notification_checks_record_identity(self):
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'send_temporary_mute_notice')
        ns = dict(time=time, pending={}, logger=Mock(), send_audit_log=AsyncMock())
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<notice>', 'exec'), ns)
        await ns['send_temporary_mute_notice'](object(), NS(id=-1001), NS(id=123), '杀神', '', None, {})
        ns['send_audit_log'].assert_not_awaited()

    async def test_api_and_timer_share_the_same_deadline(self):
        from test_ban_consistency import moderation_namespace
        ns, clock, tasks, user, chat, record, bot, *_ = moderation_namespace()
        ns['pending'].clear()
        ns.update(MUTE_SECONDS=120, CHAT_USERNAMES={}, record_stat=Mock(),
                  send_temporary_mute_notice=AsyncMock())
        async def restrict(*args, **kwargs):
            clock.now += 3  # API 花费三秒，不能从成功后重新算两分钟。
            return True
        bot.restrict_chat_member.side_effect = restrict
        await ns['_punish'](None, user, chat, '杀神测试', NS(bot=bot))
        await asyncio.gather(*tasks)
        stored = ns['pending']['-1001:42']
        self.assertEqual(stored['deadline'], bot.restrict_chat_member.call_args.kwargs['until_date'].timestamp())
        self.assertEqual(stored['deadline'], 1120)
        self.assertEqual(ns['schedule_ban'].call_args.args[-1], 117)
        self.assertTrue(bot.restrict_chat_member.call_args.kwargs['use_independent_chat_permissions'])

    async def test_notice_reports_real_delete_and_permission_results(self):
        import asyncio
        import html
        from test_ban_consistency import moderation_namespace
        ns, _, tasks, user, chat, record, bot, _, member = moderation_namespace()
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == 'send_temporary_mute_notice')
        ns.update(format_duration=lambda sec: f'{sec}秒', MUTE_SECONDS=120, _html=html,
                  NOTICE_TTL=30, beijing_now=lambda: datetime(2026, 1, 1),
                  promo_button_rows=lambda: [], InlineKeyboardButton=lambda *a, **kw: a,
                  InlineKeyboardMarkup=lambda rows: rows, send_audit_log=AsyncMock(return_value=None),
                  user_profile_link=lambda uid, username='', name='': (
                      f"<a href='https://t.me/{username or uid}'>{name or uid}</a>"),
                  delete_later=AsyncMock())
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<notice>', 'exec'), ns)
        user.mention_html = lambda: 'Fixture User'
        bot.username = 'fixture_bot'
        bot.get_chat_member.return_value = member  # 外部已经解除限制。
        chat.send_message = AsyncMock(return_value=NS())
        msg = NS(message_id=501, delete=AsyncMock(side_effect=RuntimeError('offline failure')))
        await ns['send_temporary_mute_notice'](bot, chat, user, '杀神测试', 'fixture', msg, record)
        await asyncio.gather(*tasks)
        text = chat.send_message.call_args.args[0]
        self.assertIn('回查仍可发言', text)
        self.assertIn('删除失败', text)
        self.assertNotIn('违规消息已删除', text)
        self.assertNotIn('权限回查确认', text)
