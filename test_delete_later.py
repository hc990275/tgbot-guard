"""定时撤回 delete_later：可观测日志 + 失败重试一次。"""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from notice_cleanup import NoticeCleanup

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))
NODE = next(n for n in TREE.body
            if isinstance(n, ast.AsyncFunctionDef) and n.name == 'delete_later')


def make_ns(delete_results):
    """delete_results: 依次抛出的异常（None 表示成功）。"""
    calls = {'sleep': [], 'delete': 0}
    it = iter(delete_results)

    async def fake_sleep(sec):
        calls['sleep'].append(sec)

    async def fake_delete():
        calls['delete'] += 1
        exc = next(it, None)
        if exc:
            raise exc
        return True

    msg = NS(chat=NS(id=-100123), message_id=777, delete=fake_delete)
    ns = {
        'notice_cleanup': NoticeCleanup(lambda: '-999', lambda: 30),
        'fake_sleep': fake_sleep,
        '__name__': '__main__',
    }
    exec(compile(ast.Module(body=[NODE], type_ignores=[]), '<d>', 'exec'), ns)
    return ns, msg, calls


class DeleteLaterTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_no_retry_no_warning(self):
        ns, msg, calls = make_ns([None])
        with patch('notice_cleanup.asyncio.sleep', ns['fake_sleep']), patch('notice_cleanup.logger') as logger:
            await ns['delete_later'](msg, 30)
        self.assertEqual(calls['delete'], 1)
        self.assertEqual(calls['sleep'], [30])
        logger.warning.assert_not_called()

    async def test_retry_then_success(self):
        ns, msg, calls = make_ns([RuntimeError('Message to delete not found'), None])
        with patch('notice_cleanup.asyncio.sleep', ns['fake_sleep']), patch('notice_cleanup.logger') as logger:
            await ns['delete_later'](msg, 30)
        self.assertEqual(calls['delete'], 2)
        self.assertEqual(calls['sleep'], [30, 2])
        self.assertEqual(logger.warning.call_count, 1)
        self.assertIn('重试', str(logger.warning.call_args))

    async def test_both_fail_raises_final_warning(self):
        ns, msg, calls = make_ns([RuntimeError('not found'), RuntimeError('not found again')])
        with patch('notice_cleanup.asyncio.sleep', ns['fake_sleep']), patch('notice_cleanup.logger') as logger:
            await ns['delete_later'](msg, 30)
        self.assertEqual(calls['delete'], 2)
        self.assertEqual(calls['sleep'], [30, 2])
        self.assertEqual(logger.warning.call_count, 2)
        self.assertIn('放弃', str(logger.warning.call_args))

    async def test_logs_chat_and_message_id(self):
        ns, msg, calls = make_ns([RuntimeError('not found'), RuntimeError('not found')])
        with patch('notice_cleanup.asyncio.sleep', ns['fake_sleep']), patch('notice_cleanup.logger') as logger:
            await ns['delete_later'](msg, 30)
        all_logs = str(logger.warning.call_args_list)
        self.assertIn('-100123', all_logs)
        self.assertIn('777', all_logs)


if __name__ == '__main__':
    unittest.main()
