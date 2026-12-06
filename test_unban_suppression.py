"""解封后抑制 chat_member 更新导致的进群安检死循环。"""
import ast
from contextvars import ContextVar
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import review_diagnostics

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def fn(name):
    return next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)


class UnbanSuppressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_recently_unbanned_skips_join_inspection(self):
        node = fn('inspect_new_member')
        ns = {
            'config': {'admin_tg_id': 99, 'trusted': []},
            'NEW_MEMBER_REVIEWS': {},
            'RECENTLY_UNBANNED': {123: 999.0},  # 未来截止 → 抑制中
            'time': NS(monotonic=lambda: 100.0),
            'logger': NS(info=Mock()),
            'moderation_lock': lambda *a: __import__('asyncio').Lock(),
            '_inspect_new_member': AsyncMock(return_value=(True, '广告')),
            'review_uncertain': ContextVar('join_uncertain', default=False),
            'review_diagnostics': review_diagnostics,
            'format_review_log': Mock(return_value='x'),
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<j>', 'exec'), ns)
        result = await ns['inspect_new_member'](NS(id=123, is_bot=False), NS(id=-1), NS())
        self.assertEqual(result, (False, ''))
        ns['_inspect_new_member'].assert_not_awaited()

    async def test_expired_suppression_allows_join_and_cleans(self):
        node = fn('inspect_new_member')
        ns = {
            'config': {'admin_tg_id': 99, 'trusted': []},
            'NEW_MEMBER_REVIEWS': {},
            'RECENTLY_UNBANNED': {123: 50.0},  # 已过期
            'time': NS(monotonic=lambda: 100.0),
            'logger': NS(info=Mock()),
            'moderation_lock': lambda *a: __import__('asyncio').Lock(),
            '_inspect_new_member': AsyncMock(return_value=(False, '')),
            'review_uncertain': ContextVar('join_uncertain', default=False),
            'review_diagnostics': review_diagnostics,
            'format_review_log': Mock(return_value='x'),
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<j>', 'exec'), ns)
        await ns['inspect_new_member'](NS(id=123, is_bot=False), NS(id=-1), NS())
        ns['_inspect_new_member'].assert_awaited()
        self.assertNotIn(123, ns['RECENTLY_UNBANNED'])

    def test_unban_sets_suppression(self):
        src = ast.unparse(fn('unban_user_everywhere'))
        self.assertIn('RECENTLY_UNBANNED', src)
        self.assertIn('UNBAN_SUPPRESS_SECONDS', src)


if __name__ == '__main__':
    unittest.main()
