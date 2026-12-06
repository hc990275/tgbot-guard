"""Regression checks for privileged web routes and login throttling."""
import ast
from collections import deque
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock

ROOT = Path(__file__).resolve().parent
TREE = ast.parse((ROOT / 'app.py').read_text('utf-8'))
FUNCTIONS = {node.name: node for node in ast.walk(TREE)
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def execute_functions(namespace, *names):
    nodes = [FUNCTIONS[name] for name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<web-security-tests>', 'exec'), namespace)


def routes():
    create = FUNCTIONS['create_web_app']
    result = {}
    for node in ast.walk(create):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ('add_get', 'add_post') and len(node.args) >= 2):
            result[ast.literal_eval(node.args[0])] = (node.func.attr, ast.unparse(node.args[1]))
    return result


class FakeResponse:
    def __init__(self, location=None, status=302, text='', headers=None):
        self.location, self.status, self.text, self.headers = location, status, text, headers

    def set_cookie(self, *args, **kwargs):
        self.cookie = (args, kwargs)


class FakeWeb:
    @staticmethod
    def HTTPFound(location):
        return FakeResponse(location=location)

    @staticmethod
    def Response(**kwargs):
        return FakeResponse(**kwargs)


class WebRouteSecurityTests(unittest.TestCase):
    def test_mutating_routes_are_post_and_session_guarded_before_work(self):
        routing = routes()
        expected = {
            '/api/test_ai', '/api/models', '/api/switch_provider', '/api/ai_failover',
            '/api/save_provider', '/api/delete_provider', '/update', '/restart',
            '/api/learning_log/action', '/api/fast_track/action', '/api/emoji_block/action',
            '/restart_process', '/api/blacklist/add', '/api/blacklist/remove',
            '/api/sync_god_banned', '/api/god_blacklist/add', '/api/god_blacklist/remove',
            '/api/broadcast',
        }
        self.assertTrue(expected <= routing.keys())
        for path in sorted(expected):
            method, handler_name = routing[path]
            with self.subTest(path=path):
                self.assertEqual(method, 'add_post')
                body = list(FUNCTIONS[handler_name].body)
                if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                    if isinstance(body[0].value.value, str):
                        body.pop(0)
                while body and isinstance(body[0], (ast.Global, ast.Nonlocal)):
                    body.pop(0)
                self.assertTrue(body and isinstance(body[0], ast.If))
                self.assertIn('is_authed', ast.unparse(body[0].test))

    def test_login_failure_limit_blocks_sixth_attempt_without_reading_password(self):
        now = [1000.0]
        namespace = dict(time=Mock(monotonic=lambda: now[0]), login_fail={}, login_attempts=deque(maxlen=200),
                         web=FakeWeb, hmac=__import__('hmac'), web_password=lambda: 'fixture-password',
                         session_token=lambda: 'fixture-session', logger=Mock())
        execute_functions(namespace, 'handle_login')
        request = Mock(remote='198.51.100.10')
        request.post = AsyncMock(return_value={'password': 'wrong'})
        for _ in range(5):
            response = __import__('asyncio').run(namespace['handle_login'](request))
            self.assertEqual(response.location, '/login?err=管理密码校验失败，请重试')
        request.post.reset_mock()
        response = __import__('asyncio').run(namespace['handle_login'](request))
        self.assertEqual(response.status, 429)
        request.post.assert_not_awaited()
        self.assertNotIn('wrong', repr(namespace['login_fail']))

    def test_login_global_rate_limit_and_success_cookie_flags(self):
        import asyncio
        import hmac
        now = [2000.0]
        namespace = dict(time=Mock(monotonic=lambda: now[0]), login_fail={},
                         login_attempts=deque([now[0]] * 60, maxlen=200), web=FakeWeb, hmac=hmac,
                         web_password=lambda: 'fixture-password', session_token=lambda: 'fixture-session', logger=Mock())
        execute_functions(namespace, 'handle_login')
        blocked_request = Mock(remote='198.51.100.11')
        blocked_request.post = AsyncMock()
        response = asyncio.run(namespace['handle_login'](blocked_request))
        self.assertEqual(response.status, 429)
        blocked_request.post.assert_not_awaited()

        namespace['login_attempts'].clear()
        success_request = Mock(remote='198.51.100.12', secure=True)
        success_request.post = AsyncMock(return_value={'password': 'fixture-password'})
        response = asyncio.run(namespace['handle_login'](success_request))
        self.assertEqual(response.location, '/')
        self.assertTrue(response.cookie[1]['httponly'])
        self.assertTrue(response.cookie[1]['secure'])
        self.assertEqual(response.cookie[1]['samesite'], 'Strict')


if __name__ == '__main__':
    unittest.main()
