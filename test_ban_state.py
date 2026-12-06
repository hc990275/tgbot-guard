import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text())


def load_ensure_ban():
    node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'ensure_permanent_ban')
    ns = {
        'logger': Mock(),
        'ChatMemberStatus': NS(BANNED='kicked'),
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<ban>', 'exec'), ns)
    return ns['ensure_permanent_ban']


class EnsurePermanentBanTests(unittest.IsolatedAsyncioTestCase):
    async def test_no_precheck_and_single_idempotent_ban_call(self):
        # 预查已移除：直接 banChatMember（对已封用户幂等），每群只一次往返。
        ensure = load_ensure_ban()
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='kicked')),
                 ban_chat_member=AsyncMock(return_value=True))
        outcome = {}
        self.assertTrue(await ensure(bot, -1001, 42, reason='广告', outcome=outcome))
        bot.ban_chat_member.assert_awaited_once_with(-1001, 42, revoke_messages=True)
        bot.get_chat_member.assert_not_awaited()
        self.assertEqual(outcome, {'actor': 'self', 'status': 'direct', 'called': True})

    async def test_ban_api_failure_propagates(self):
        ensure = load_ensure_ban()
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='member')),
                 ban_chat_member=AsyncMock(return_value=False))
        with self.assertRaises(RuntimeError):
            await ensure(bot, -1001, 42)

    async def test_ban_api_exception_propagates(self):
        # 无权限/网络异常不被吞掉，调用方仍走原有失败/重试/存证分支。
        ensure = load_ensure_ban()
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='member')),
                 ban_chat_member=AsyncMock(side_effect=RuntimeError('not enough rights')))
        with self.assertRaises(RuntimeError):
            await ensure(bot, -1001, 42)

    def test_every_ban_call_site_uses_the_state_helper(self):
        direct = [n for n in ast.walk(TREE)
                  if isinstance(n, ast.Attribute) and n.attr == 'ban_chat_member'
                  and isinstance(n.ctx, ast.Load)]
        # Only the helper itself may call the raw API.
        self.assertEqual(len(direct), 1)
        helper = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'ensure_permanent_ban')
        self.assertIn(direct[0], list(ast.walk(helper)))

    def test_helper_no_longer_prechecks_member_state(self):
        helper = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'ensure_permanent_ban')
        self.assertNotIn('get_chat_member', ast.unparse(helper))


class BanOutcomeDescriptionTests(unittest.TestCase):
    def setUp(self):
        node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'describe_ban_outcome')
        ns = {}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<desc>', 'exec'), ns)
        self.describe = ns['describe_ban_outcome']

    def test_self_ban(self):
        text = self.describe({'actor': 'self', 'called': True, 'status': 'member'})
        self.assertIn('本机器人已调用封禁 API', text)
        self.assertNotIn('此前已处于封禁', text)

    def test_existing_ban_does_not_claim_api_call(self):
        text = self.describe({'actor': 'existing', 'called': False, 'status': 'kicked'})
        self.assertIn('此前已处于封禁状态', text)
        self.assertIn('无法确认由哪个机器人或管理员执行', text)
        self.assertIn('跳过重复封禁', text)
        self.assertNotIn('本机器人已调用封禁 API', text)

    def test_missing_outcome_is_conservative(self):
        text = self.describe(None)
        self.assertIn('尚未回查确认', text)
        self.assertNotIn('本机器人已确认', text)
        self.assertNotIn('已调用封禁 API', text)
