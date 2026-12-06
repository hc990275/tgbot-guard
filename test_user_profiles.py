"""身份快照：移黑/清库后仍能显示昵称与 @用户名（离线，无网络）。"""
import ast
import asyncio
import html
import re
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock


def func(name):
    return next(node for node in ast.parse(Path('app.py').read_text()).body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name)


class UserProfileTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = dict(
            asyncio=asyncio, json=__import__('json'), re=re, _html=html,
            USER_INFO_CACHE={}, USER_PROFILES={}, USER_PROFILES_LIMIT=50000,
            USER_PROFILES_FILE=Path('/not-used/user_profiles.json'),
            BANNED_USERS={}, GOD_BANNED_USERS={}, USER_GROUP_STATS={}, pending={},
            logger=Mock(), config={'trusted': []}, CHAT_USERNAMES={},
            beijing_now=lambda: datetime(2026, 11, 30, 16, 0, 0),
            atomic_write=Mock(),
            clean_surrogates=lambda value: value,
            InlineKeyboardMarkup=type('Keyboard', (), {
                '__init__': lambda self, rows: setattr(self, 'rows', rows)}),
            InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
            check_god_banned_full=AsyncMock(return_value=(False, '')),
            remove_banned_user=lambda uid: self.ns['BANNED_USERS'].pop(str(uid), None),
            remove_god_banned_user=lambda uid, strict=False: False,
        )
        nodes = [func('_is_placeholder_name'), func('_display_identity'),
                 func('remember_user_profile'), func('purge_ban_records'),
                 func('resolve_query_identity'), func('user_profile_link')]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<user-profiles>', 'exec'), self.ns)
        self.bot = NS(get_chat=AsyncMock(side_effect=RuntimeError('unavailable')),
                      get_chat_member=AsyncMock(side_effect=RuntimeError('unavailable')))

    def test_identity_is_written_once_and_only_when_changed(self):
        remember = self.ns['remember_user_profile']
        self.assertTrue(remember(5632292986, '@Ruin_ruin', '樂 可'))
        self.assertEqual(self.ns['atomic_write'].call_count, 1)
        self.assertFalse(remember(5632292986, 'Ruin_ruin', '樂 可'))
        self.assertEqual(self.ns['atomic_write'].call_count, 1)
        self.assertTrue(remember(5632292986, 'Ruin_ruin', '新名字'))
        self.assertEqual(self.ns['USER_PROFILES']['5632292986']['full_name'], '新名字')
        self.assertEqual(self.ns['atomic_write'].call_count, 2)

    def test_purge_keeps_identity_after_ban_record_is_removed(self):
        uid = 5632292986
        self.ns['BANNED_USERS'][str(uid)] = {
            'username': 'Ruin_ruin', 'full_name': '樂 可', 'reason': '#分析样本',
            'chat_id': 0, 'chat_title': '其他广告群样本'}
        removed_own, _ = self.ns['purge_ban_records'](uid)
        self.assertTrue(removed_own)
        self.assertNotIn(str(uid), self.ns['BANNED_USERS'])
        self.assertEqual(self.ns['USER_PROFILES'][str(uid)]['username'], 'Ruin_ruin')
        self.assertEqual(self.ns['USER_PROFILES'][str(uid)]['full_name'], '樂 可')

    async def test_query_identity_falls_back_to_profile_without_ban_record(self):
        self.ns['USER_PROFILES']['5632292986'] = {
            'username': 'Ruin_ruin', 'full_name': '樂 可', 'updated_at': '2026-11-30 16:00:00'}
        name, handle = await self.ns['resolve_query_identity'](5632292986, self.bot)
        self.assertEqual(name, '樂 可')
        self.assertEqual(handle, '@Ruin_ruin')
        link = self.ns['user_profile_link'](5632292986, 'Ruin_ruin', name)
        self.assertIn('https://t.me/Ruin_ruin', link)
        self.assertIn('樂 可', link)

    def test_missing_subject_does_not_create_anonymous_profile(self):
        remember = self.ns['remember_user_profile']
        self.assertFalse(remember(42, '', ''))
        self.assertEqual(self.ns['USER_PROFILES'], {})
        self.ns['atomic_write'].assert_not_called()


class HookPlacementTests(unittest.TestCase):
    def test_profile_hooks_exist_outside_moderation_state(self):
        source = Path('app.py').read_text()
        self.assertIn('load_user_profiles()', source)
        self.assertIn('remember(uid, record.get', source)
        self.assertIn("records = [(globals().get('USER_PROFILES')", source)
        self.assertIn('USER_PROFILES_FILE = ROOT / "user_profiles.json"', source)


if __name__ == '__main__':
    unittest.main()
