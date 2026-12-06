"""轮询健康看门狗：检测 getUpdates 假死并主动重建连接。"""
import ast
import asyncio
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def fn(name):
    return next(n for n in TREE.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


class PollingHealthTests(unittest.IsolatedAsyncioTestCase):
    def _build(self, getme_results):
        """构造 watchdog 运行环境；getme_results 为每次 get_me 的返回值或异常实例。"""
        import itertools
        seq = itertools.cycle(getme_results)
        state = {'fail': 0, 'stop': 0, 'start_polling': 0, 'notices': [], 'sleeps': []}

        async def fake_get_me():
            r = next(seq)
            if isinstance(r, Exception):
                raise r
            return NS(id=123, username='s5xgfwq_bot')

        async def fake_stop():
            state['stop'] += 1

        async def fake_start_polling(**kwargs):
            state['start_polling'] += 1

        async def fake_notify(bot, text):
            state['notices'].append(text)

        async def fake_delete_webhook(**kwargs):
            return True

        async def fake_sleep(sec):
            state['sleeps'].append(sec)
            # 用真实 sleep(0) 让出事件循环，避免忙等；用计数控制循环退出。
            await asyncio.sleep(0)

        app = NS(
            bot=NS(get_me=fake_get_me, delete_webhook=fake_delete_webhook),
            updater=NS(running=True, stop=fake_stop, start_polling=fake_start_polling),
        )
        ns = {
            'asyncio': NS(sleep=fake_sleep, wait_for=lambda coro, timeout: coro,
                          CancelledError=asyncio.CancelledError),
            'time': NS(monotonic=lambda: 1000.0),
            'logger': NS(warning=Mock(), info=Mock(), error=Mock()),
            'log_exception': Mock(),
            'notify_admin_error': fake_notify,
            'POLL_HEALTH_CHECK_INTERVAL': 30,
            'POLL_HEALTH_GETME_TIMEOUT': 10,
            'POLL_HEALTH_FAIL_THRESHOLD': 3,
            'LAST_UPDATE_TS': 900.0,
            'bot_app': app,
            'Update': NS(ALL_TYPES=[]),
            'polling_error_callback': lambda exc: None,
        }
        node = fn('polling_health_watchdog')
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<w>', 'exec'), ns)
        return ns, app, state

    async def test_all_probes_ok_never_rebuilds(self):
        ns, app, state = self._build([None])
        # 跑 5 次循环后强制退出：把 bot_app 置 None
        async def fake_sleep(sec):
            state['sleeps'].append(sec)
            if len(state['sleeps']) >= 5:
                ns['bot_app'] = None
            await asyncio.sleep(0)
        ns['asyncio'].sleep = fake_sleep
        await ns['polling_health_watchdog'](app)
        self.assertEqual(state['stop'], 0)
        self.assertEqual(state['start_polling'], 0)

    async def test_rebuilds_after_consecutive_failures(self):
        ns, app, state = self._build([TimeoutError('timeout')])
        # 失败 3 次后触发重建；重建后 next seq 仍失败会再次计数，所以重建后立即退出
        async def fake_sleep(sec):
            state['sleeps'].append(sec)
            if state['start_polling'] >= 1:
                ns['bot_app'] = None
            await asyncio.sleep(0)
        ns['asyncio'].sleep = fake_sleep
        await ns['polling_health_watchdog'](app)
        self.assertGreaterEqual(state['stop'], 1)
        self.assertGreaterEqual(state['start_polling'], 1)
        self.assertTrue(any('重建' in n or '恢复' in n for n in state['notices']))

    async def test_probe_ok_resets_fail_counter(self):
        # 失败、失败、成功后重复；不应达到阈值触发重建
        ns, app, state = self._build([TimeoutError('x'), TimeoutError('x'), None])
        async def fake_sleep(sec):
            state['sleeps'].append(sec)
            if len(state['sleeps']) >= 6:
                ns['bot_app'] = None
            await asyncio.sleep(0)
        ns['asyncio'].sleep = fake_sleep
        await ns['polling_health_watchdog'](app)
        self.assertEqual(state['start_polling'], 0)


class WiringTests(unittest.TestCase):
    def test_touch_handler_registered_first(self):
        src = ast.unparse(fn('register_handlers'))
        self.assertIn('TypeHandler', src)
        self.assertIn('_touch_last_update', src)
        self.assertIn('group=-4', src)  # Receipt precedes blacklist-command and pending gates.

    def test_health_watchdog_started(self):
        src = ast.unparse(fn('_start_telegram_bot_once'))
        self.assertIn('polling_health_watchdog', src)
        self.assertIn('telegram_startup_supervisor', ast.unparse(fn('main')))

    def test_network_error_not_lying(self):
        src = ast.unparse(fn('polling_error_callback'))
        self.assertNotIn('已平滑重试恢复', src)
        self.assertIn('LAST_NETWORK_ERROR_TS', src)


class StartupSupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_retries_then_success_stops_restarting(self):
        sleeps, attempts = [], []
        ns = {'bot_app': None, 'config': {'bot_token': 'test'},
              'TELEGRAM_START_RETRY': True, 'TELEGRAM_START_RETRY_DELAY': 30,
              'TELEGRAM_START_RETRY_MAX_DELAY': 300,
              'logger': NS(info=Mock(), warning=Mock())}
        async def start():
            attempts.append(1)
            if len(attempts) == 3:
                ns['bot_app'] = object()
        async def sleep(delay):
            sleeps.append(delay)
            if len(sleeps) >= 5:
                raise asyncio.CancelledError()
        ns.update(start_telegram_bot=start, asyncio=NS(sleep=sleep))
        exec(compile(ast.Module(body=[fn('telegram_startup_supervisor')], type_ignores=[]), '<s>', 'exec'), ns)
        with self.assertRaises(asyncio.CancelledError):
            await ns['telegram_startup_supervisor']()
        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleeps[:3], [30, 60, 30])

    async def test_failure_backoff_is_capped(self):
        sleeps = []
        ns = {'bot_app': None, 'config': {'bot_token': 'test'},
              'TELEGRAM_START_RETRY': True, 'TELEGRAM_START_RETRY_DELAY': 30,
              'TELEGRAM_START_RETRY_MAX_DELAY': 300,
              'logger': NS(info=Mock(), warning=Mock())}
        async def start():
            pass
        async def sleep(delay):
            sleeps.append(delay)
            if len(sleeps) == 7:
                raise asyncio.CancelledError()
        ns.update(start_telegram_bot=start, asyncio=NS(sleep=sleep))
        exec(compile(ast.Module(body=[fn('telegram_startup_supervisor')], type_ignores=[]), '<s>', 'exec'), ns)
        with self.assertRaises(asyncio.CancelledError):
            await ns['telegram_startup_supervisor']()
        self.assertEqual(sleeps, [30, 60, 120, 240, 300, 300, 300])


class SpeedPipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_history_flush_coalesces_and_flushes_on_cancel(self):
        save = Mock()
        ns = {'asyncio': asyncio, 'history_flush_task': None, 'bg_tasks': set(),
              'save_user_group_stats': save}
        exec(compile(ast.Module(body=[fn('schedule_history_flush')], type_ignores=[]), '<flush>', 'exec'), ns)
        ns['schedule_history_flush']()
        task = ns['history_flush_task']
        ns['schedule_history_flush']()
        self.assertIs(task, ns['history_flush_task'])
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        save.assert_called_once()

    async def test_cross_group_finishes_all_targets_with_bounded_concurrency(self):
        active, maximum, completed = 0, 0, []
        async def ban(bot, cid, uid, reason):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0)
            completed.append(cid)
            active -= 1
        ns = {'asyncio': asyncio, 'time': NS(monotonic=lambda: 1),
              'config': {'trusted': []}, 'ROOT': Path('/not-used'),
              'fast_track': NS(remove=Mock()), 'FAST_TRACK': {}, 'RECENTLY_UNBANNED': {},
              'UNBAN_CHALLENGES': {}, 'pending': {}, 'timers': {}, 'save_state': Mock(),
              'moderation_lock': lambda *args: asyncio.Lock(),
              'USER_INFO_CACHE': {}, 'skip_chat_ids': None, 'add_banned_user': Mock(),
              'group_control': NS(states={str(-i): {} for i in range(1, 6)}),
              'ensure_permanent_ban': ban, 'cross_group_slots': asyncio.Semaphore(3),
              'CROSS_BAN_GROUP_TIMEOUT': 30.0,
              'purge_user_messages': AsyncMock(return_value=dict(known=0, accepted=0, failed=0, unknown=0)),
              'logger': NS(info=Mock(), warning=Mock())}
        exec(compile(ast.Module(body=[fn('ban_user_everywhere')], type_ignores=[]), '<ban>', 'exec'), ns)
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='kicked', until_date=None)))
        first = await ns['ban_user_everywhere'](123, 'test', bot, chat_id=-9)
        self.assertEqual(first, 6)
        self.assertEqual(set(completed), {-1, -2, -3, -4, -5, -9})
        completed.clear()
        second = await ns['ban_user_everywhere'](123, 'test', bot, chat_id=-9, skip_chat_ids={-9})
        self.assertEqual(second, 6)  # 已执行群仍回查并列账，不重复调用封禁。
        self.assertEqual(len(second.rows), 6)
        self.assertEqual(set(completed), {-1, -2, -3, -4, -5})
        self.assertEqual(ns['purge_user_messages'].await_count, 12)
        self.assertLessEqual(maximum, 3)

    def test_direct_ban_notifies_source_group_before_other_groups(self):
        node = fn('_punish')
        source = ast.unparse(node)
        self.assertLess(source.index('await send_direct_ban_notice'),
                        source.index('ban_user_everywhere'))
        self.assertIn('spawn(record_action_receipt', source)
        self.assertIn('update_ban_progress', source)
        self.assertIn('update_ban_result', source)
        self.assertIn('skip_chat_ids={chat.id}', source)
        self.assertIn('persist_record=False', source)
        direct_branch = next(n for n in ast.walk(node)
                             if isinstance(n, ast.If) and isinstance(n.test, ast.Name)
                             and n.test.id == 'direct_ban')
        self.assertIn('ban_user_everywhere', ast.unparse(direct_branch))

    def test_ai_only_notice_does_not_escalate_cross_group(self):
        source = ast.unparse(fn('_punish'))
        direct_branch = next(n for n in ast.walk(fn('_punish'))
                             if isinstance(n, ast.If) and isinstance(n.test, ast.Name)
                             and n.test.id == 'direct_ban')
        self.assertIn('ban_user_everywhere', ast.unparse(direct_branch))
        self.assertNotIn('ban_user_everywhere', ast.unparse(fn('send_temporary_mute_notice')))


if __name__ == '__main__':
    unittest.main()
