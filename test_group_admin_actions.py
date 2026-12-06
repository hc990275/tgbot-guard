"""Offline tests for the admin group permission check and leave-group actions."""
import ast
import asyncio
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

APP = Path('app.py')


def load_functions(*names):
    tree = ast.parse(APP.read_text())
    body = [n for n in tree.body
            if (isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names)
            or (isinstance(n, ast.Assign)
                and any(getattr(t, 'id', None) in names for t in n.targets))]
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'app.py', 'exec'), namespace)
    return namespace


class FakeGroupControl:
    def __init__(self, states):
        self.states = dict(states)
        self._rights_cache = {}
        self.generation = 0
        self.forgotten = []

    def forget(self, chat_id):
        self.states.pop(str(chat_id), None)
        self._rights_cache.pop(chat_id, None)
        self.generation += 1
        self.forgotten.append(chat_id)


class FakeRequest:
    def __init__(self, data):
        self.data = data

    async def json(self):
        return self.data


class GroupAdminActionTests(unittest.IsolatedAsyncioTestCase):
    def build(self, states=None, member=None, member_error=None, leave_error=None,
              chat_kind='supergroup', chat_error=None, authed=True):
        states = states or {'-1001': {'title': 'Fixture Group', 'enabled': True}}
        group_control = FakeGroupControl(states)
        bot = types.SimpleNamespace(
            id=99,
            get_chat_member=AsyncMock(return_value=member, side_effect=member_error),
            leave_chat=AsyncMock(side_effect=leave_error),
            get_chat=AsyncMock(return_value=types.SimpleNamespace(type=chat_kind),
                               side_effect=chat_error),
        )
        timer = types.SimpleNamespace(cancel=lambda: timer_cancelled.append(True))
        timer_cancelled = []
        pending = {'-1001:7': {'stage': 'mute'}, '-1001:8': {'stage': 'mute'},
                   '-2002:9': {'stage': 'mute'}}
        timers = {'-1001:7': timer, '-1001:8': timer, '-2002:9': timer}
        titles = {-1001: 'Fixture Group', -2002: 'Other'}
        usernames = {-1001: 'fixture_group'}
        fake_web = types.SimpleNamespace(
            json_response=lambda payload, status=200: types.SimpleNamespace(
                payload=payload, status=status))
        ns = load_functions('_managed_group_title', '_chat_probe', 'handle_group_permissions',
                            'handle_group_leave', 'GROUP_STATUS_LABELS',
                            '_ALREADY_LEFT_HINTS', '_CHAT_GONE_HINTS')
        ns.update(
            web=fake_web, is_authed=lambda request: authed, logger=types.SimpleNamespace(
                warning=lambda *a, **k: None, info=lambda *a, **k: None),
            group_control=group_control,
            bot_app=types.SimpleNamespace(bot=bot),
            asyncio=asyncio,
            pending=pending, timers=timers, save_state=lambda: None,
            CHAT_TITLES=titles, CHAT_USERNAMES=usernames,
            timer_cancelled=timer_cancelled,
            GROUP_STATUS_LABELS={'creator': '群主', 'administrator': '管理员',
                                 'member': '普通成员', 'restricted': '受限成员',
                                 'left': '已退出', 'kicked': '已被移出'},
        )
        return ns, group_control, bot, pending, timers, titles, usernames, timer_cancelled

    async def test_permissions_requires_auth_valid_managed_chat_and_ready_bot(self):
        ns, *_ = self.build(authed=False)
        self.assertEqual((await ns['handle_group_permissions'](FakeRequest({}))).status, 401)
        ns, *_ = self.build()
        self.assertEqual((await ns['handle_group_permissions'](FakeRequest({'chat_id': 'abc'}))).status, 400)
        self.assertEqual((await ns['handle_group_permissions'](FakeRequest({'chat_id': '-9999'}))).status, 404)
        ns['bot_app'] = None
        self.assertEqual((await ns['handle_group_permissions'](FakeRequest({'chat_id': '-1001'}))).status, 503)

    async def test_permissions_reports_ready_creator_and_limited_admin(self):
        creator = types.SimpleNamespace(status='creator')
        ns, _, bot, *_ = self.build(member=creator)
        response = await ns['handle_group_permissions'](FakeRequest({'chat_id': '-1001'}))
        self.assertEqual(response.status, 200)
        self.assertTrue(response.payload['ready'])
        self.assertEqual(response.payload['status_label'], '群主')
        self.assertEqual(response.payload['title'], 'Fixture Group')
        self.assertTrue(response.payload['permissions']['can_delete_messages'])
        bot.get_chat_member.assert_awaited_once_with(-1001, 99)

        limited = types.SimpleNamespace(status='administrator', can_delete_messages=True,
                                        can_restrict_members=False, can_invite_users=True,
                                        can_pin_messages=False, can_manage_chat=True)
        ns, *_ = self.build(member=limited)
        response = await ns['handle_group_permissions'](FakeRequest({'chat_id': '-1001'}))
        self.assertFalse(response.payload['ready'])
        self.assertFalse(response.payload['permissions']['can_restrict_members'])
        self.assertTrue(response.payload['permissions']['can_invite_users'])

    async def test_permissions_reports_bot_no_longer_in_chat(self):
        ns, *_ = self.build(member=types.SimpleNamespace(status='left'))
        response = await ns['handle_group_permissions'](FakeRequest({'chat_id': '-1001'}))
        self.assertEqual(response.status, 200)
        self.assertFalse(response.payload['in_chat'])
        self.assertFalse(response.payload['ready'])

    async def test_permissions_probe_failure_is_not_a_verdict(self):
        ns, group_control, *_ = self.build(member_error=RuntimeError('temporary'))
        response = await ns['handle_group_permissions'](FakeRequest({'chat_id': '-1001'}))
        self.assertEqual(response.status, 502)
        self.assertIn('-1001', group_control.states)

    async def test_leave_requires_confirmation_and_managed_chat(self):
        ns, group_control, bot, *_ = self.build()
        self.assertEqual((await ns['handle_group_leave'](FakeRequest({'chat_id': '-1001'}))).status, 400)
        self.assertEqual((await ns['handle_group_leave'](
            FakeRequest({'chat_id': '-9999', 'confirm': True}))).status, 404)
        bot.leave_chat.assert_not_awaited()
        self.assertIn('-1001', group_control.states)

    async def test_leave_success_cleans_state_pending_timers_and_caches(self):
        ns, group_control, bot, pending, timers, titles, usernames, cancelled = self.build()
        response = await ns['handle_group_leave'](
            FakeRequest({'chat_id': '-1001', 'confirm': True}))
        self.assertEqual(response.status, 200)
        self.assertFalse(response.payload['already_left'])
        self.assertEqual(response.payload['title'], 'Fixture Group')
        bot.leave_chat.assert_awaited_once_with(-1001)
        self.assertNotIn('-1001', group_control.states)
        self.assertEqual(group_control.forgotten, [-1001])
        self.assertEqual(set(pending), {'-2002:9'})
        self.assertEqual(set(timers), {'-2002:9'})
        self.assertEqual(len(cancelled), 2)
        self.assertNotIn(-1001, titles)
        self.assertNotIn(-1001, usernames)

    async def test_leave_already_gone_still_cleans_local_state(self):
        ns, group_control, bot, *_ = self.build(
            leave_error=RuntimeError('Bad Request: user not participant'))
        response = await ns['handle_group_leave'](
            FakeRequest({'chat_id': '-1001', 'confirm': True}))
        self.assertEqual(response.status, 200)
        self.assertTrue(response.payload['already_left'])
        self.assertNotIn('-1001', group_control.states)

    async def test_leave_private_chat_only_clears_local_state(self):
        ns, group_control, bot, pending, timers, titles, usernames, cancelled = self.build(
            leave_error=RuntimeError('Bad Request: chat not found'), chat_kind='private')
        response = await ns['handle_group_leave'](
            FakeRequest({'chat_id': '-1001', 'confirm': True}))
        self.assertEqual(response.status, 200)
        self.assertTrue(response.payload['already_left'])
        self.assertTrue(response.payload['not_group'])
        self.assertNotIn('-1001', group_control.states)
        self.assertEqual(set(pending), {'-2002:9'})
        self.assertNotIn(-1001, titles)

    async def test_leave_private_chat_with_unrecognized_error_text_still_clears_state(self):
        # Telegram 对私聊 leaveChat 可能只回 PEER_ID_INVALID 之类文案；
        # 不能靠文案判断类型，否则合理清理会被报成“退出失败”。
        ns, group_control, bot, *_ = self.build(
            leave_error=RuntimeError('PEER_ID_INVALID'), chat_kind='private')
        response = await ns['handle_group_leave'](
            FakeRequest({'chat_id': '-1001', 'confirm': True}))
        self.assertEqual(response.status, 200)
        self.assertTrue(response.payload['not_group'])
        self.assertNotIn('-1001', group_control.states)
        bot.get_chat.assert_awaited_once_with(-1001)

    async def test_leave_deleted_chat_clears_local_state(self):
        ns, group_control, *_ = self.build(
            leave_error=RuntimeError('Bad Request: chat not found'),
            chat_error=RuntimeError('Bad Request: chat not found'))
        response = await ns['handle_group_leave'](
            FakeRequest({'chat_id': '-1001', 'confirm': True}))
        self.assertEqual(response.status, 200)
        self.assertTrue(response.payload['already_left'])
        self.assertFalse(response.payload['not_group'])
        self.assertNotIn('-1001', group_control.states)

    async def test_permissions_on_private_chat_explains_not_group(self):
        ns, group_control, *_ = self.build(
            member_error=RuntimeError('Bad Request: member not found'), chat_kind='private')
        response = await ns['handle_group_permissions'](FakeRequest({'chat_id': '-1001'}))
        self.assertEqual(response.status, 400)
        self.assertTrue(response.payload['not_group'])
        self.assertIn('私聊', response.payload['error'])
        self.assertIn('-1001', group_control.states)

    async def test_leave_failure_keeps_local_state(self):
        ns, group_control, bot, pending, *_ = self.build(
            leave_error=RuntimeError('Internal Server Error'))
        response = await ns['handle_group_leave'](
            FakeRequest({'chat_id': '-1001', 'confirm': True}))
        self.assertEqual(response.status, 502)
        self.assertIn('-1001', group_control.states)
        self.assertIn('-1001:7', pending)


if __name__ == '__main__':
    unittest.main()
