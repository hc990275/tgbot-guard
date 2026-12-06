"""Ordering tests for hard-evidence bans.

Fixed order: source-group ban -> source-group audit card -> other groups.
While the cross-group fan-out runs longer than CROSS_BAN_NOTICE_DELAY, the
card shows an in-progress line and is later edited in place to the full
per-group result.
"""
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
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'app.py', 'exec'), namespace)
    return namespace


class BanOrderTests(unittest.IsolatedAsyncioTestCase):
    def build(self, *, cross_delay=0.0, fail_cross=False, hang_cross=False,
              final_result='message'):
        calls = []

        async def ensure_ban(bot, chat_id, user_id, **kwargs):
            calls.append(('ban', chat_id))
            return True

        async def cross_ban(uid, reason, bot, **kwargs):
            calls.append(('cross_start', kwargs.get('skip_chat_ids')))
            if hang_cross:
                await asyncio.sleep(3600)
            await asyncio.sleep(cross_delay)
            if fail_cross:
                raise RuntimeError('telegram down')
            calls.append(('cross_done',))
            return [{'chat_id': -2002, 'status': 'ok'}]

        async def notice(bot, chat, user, reason, text, outcome=None):
            calls.append(('notice', chat.id, 'cross_group' in (outcome or {})))
            return types.SimpleNamespace(message_id=777, seq=1823)

        async def progress(bot, log_msg, chat, user, reason, text, outcome, remaining):
            calls.append(('progress', log_msg.message_id, remaining))
            return types.SimpleNamespace(message_id=777)

        async def final(bot, log_msg, chat, user, reason, text, outcome, receipt, note=''):
            calls.append(('final', log_msg.message_id, None if receipt is None else len(receipt),
                          note))
            if final_result is None:
                return None
            return types.SimpleNamespace(message_id=777)

        def spawn(coro):
            calls.append(('spawn', getattr(coro, '__name__', '')))
            coro.close()
            return None

        async def receipt(bot, uid, result):
            calls.append(('receipt', uid))

        async def finish_later(*args, **kwargs):
            calls.append(('finish_later',))

        ns = load_functions('_punish')
        ns.update(
            asyncio=asyncio,
            CROSS_BAN_NOTICE_DELAY=getattr(self, 'delay', 2.0),
            CROSS_BAN_TOTAL_TIMEOUT=getattr(self, 'total_timeout', 45.0),
            moderation_locks={},
            group_control=types.SimpleNamespace(
                active=AsyncMock(return_value=True),
                states={-1001: {'title': 'Detected Group'}, -2002: {'title': 'Other Group'}}),
            pending={}, save_state=lambda: None,
            ensure_permanent_ban=ensure_ban,
            add_banned_user=lambda **kwargs: calls.append(('record', kwargs.get('user_id'))),
            send_direct_ban_notice=notice,
            ban_user_everywhere=cross_ban,
            update_ban_progress=progress,
            update_ban_result=final,
            cross_group_timeout_receipt=lambda chat_id, chat_title: [
                {'chat_id': chat_id, 'status': 'accepted'},
                {'chat_id': -2002, 'status': 'unknown'}],
            finish_cross_group_later=finish_later,
            record_action_receipt=receipt,
            spawn=spawn,
            logger=types.SimpleNamespace(error=lambda *a, **k: None, info=lambda *a, **k: None,
                                         warning=lambda *a, **k: None),
            USER_INFO_CACHE={}, CHAT_TITLES={}, timers={},
            datetime=__import__('datetime').datetime,
            timezone=__import__('datetime').timezone,
            ChatPermissions=object, MUTE_SECONDS=600, time=__import__('time'),
            mod_globals=lambda: {},
        )
        return ns, calls

    def args(self):
        chat = types.SimpleNamespace(id=-1001, title='Detected Group', username='')
        user = types.SimpleNamespace(id=42, username='spammer', full_name='Spammer')
        msg = types.SimpleNamespace(delete=AsyncMock(return_value=True), new_chat_members=None)
        return msg, user, chat, types.SimpleNamespace(bot=object())

    async def test_source_group_ban_then_notice_then_other_groups(self):
        ns, calls = self.build()
        msg, user, chat, ctx = self.args()
        await ns['_punish'](msg, user, chat, '命中关键词「拿码来捡钱」', ctx,
                            text='拿码来捡钱', direct_ban=True)
        order = [c[0] for c in calls]
        self.assertEqual(order, ['ban', 'record', 'notice', 'cross_start', 'cross_done', 'final'])
        self.assertEqual(calls[0][1], -1001)
        # 本群通知发送时还没有跨群结果，避免把未完成的跨群处置写进本群回执
        self.assertFalse(calls[2][2])
        self.assertEqual(calls[3][1], {-1001})
        self.assertNotIn('progress', order)

    async def test_slow_cross_ban_shows_progress_before_final_result(self):
        self.delay = 0.01
        ns, calls = self.build(cross_delay=0.05)
        msg, user, chat, ctx = self.args()
        await ns['_punish'](msg, user, chat, '命中关键词', ctx, text='x', direct_ban=True)
        names = [c[0] for c in calls]
        self.assertLess(names.index('notice'), names.index('progress'))
        self.assertLess(names.index('progress'), names.index('cross_done'))
        self.assertLess(names.index('cross_done'), names.index('final'))
        progress = next(c for c in calls if c[0] == 'progress')
        self.assertEqual(progress[1], 777)
        # 源群自身不算“其余群组”
        self.assertEqual(progress[2], 1)
        final = next(c for c in calls if c[0] == 'final')
        self.assertEqual(final[1], 777)
        self.assertEqual(final[2], 1)      # 正常完成时内嵌逐群回执
        self.assertEqual(final[3], '')     # 不使用兜底文案

    async def test_failed_final_edit_falls_back_to_separate_receipt(self):
        ns, calls = self.build(final_result=None)
        msg, user, chat, ctx = self.args()
        await ns['_punish'](msg, user, chat, '命中关键词', ctx, text='x', direct_ban=True)
        self.assertIn(('spawn', 'receipt'), calls)
        self.assertEqual([c for c in calls if c[0] == 'spawn'][0][1], 'receipt')

    async def test_cross_ban_failure_still_writes_a_final_state(self):
        # 跨群处置失败也必须有终态：卡片不能停在“本群封禁API已接受”。
        ns, calls = self.build(fail_cross=True)
        msg, user, chat, ctx = self.args()
        await ns['_punish'](msg, user, chat, '命中关键词', ctx, text='x', direct_ban=True)
        names = [c[0] for c in calls]
        self.assertEqual(names, ['ban', 'record', 'notice', 'cross_start', 'final'])
        final = next(c for c in calls if c[0] == 'final')
        self.assertIsNone(final[2])        # 没有逐群回执可内嵌
        self.assertIn('其余群组处置未完成', final[3])

    async def test_hung_cross_ban_times_out_instead_of_staying_in_progress(self):
        # 线上事故回归：fan-out 悬挂时卡片必须推进到终态，不能永远显示“处置中”，
        # 也不能像 #1833 那样只写一句“需人工核查”却不列出任何群组。
        self.delay = 0.01
        self.total_timeout = 0.05
        ns, calls = self.build(hang_cross=True)
        msg, user, chat, ctx = self.args()
        await ns['_punish'](msg, user, chat, '命中关键词', ctx, text='x', direct_ban=True)
        names = [c[0] for c in calls]
        self.assertIn('progress', names)
        self.assertIn('final', names)
        final = next(c for c in calls if c[0] == 'final')
        self.assertEqual(final[2], 2)      # 超时也列出全部群组（本群 + 其余）
        self.assertIn('暂按未确认列出', final[3])
        self.assertIn('后台完成后自动更新', final[3])
        # 原 fan-out 仍被 shield 保住，交给后台续跑并回写真实结果。
        self.assertIn(('spawn', 'finish_later'), calls)
        self.assertNotIn(('spawn', 'receipt'), calls)


class TimeoutReceiptTests(unittest.IsolatedAsyncioTestCase):
    """整轮超时的兜底账目：必须列出全部受控群，而不是只给一句“需人工核查”。"""

    def test_timeout_receipt_lists_every_group(self):
        ns = load_functions('cross_group_timeout_receipt')
        ns.update(
            group_control=types.SimpleNamespace(states={
                -1001: {'title': 'Source'}, -2002: {'title': 'Other'},
                -3003: {'title': 'Third'}}),
            CHAT_TITLES={})
        result = ns['cross_group_timeout_receipt'](-1001, 'Source')
        rows = {row['chat_id']: row for row in result.rows}
        self.assertEqual(set(rows), {-1001, -2002, -3003})
        self.assertEqual(rows[-1001]['status'], 'accepted')
        # 卡片只读 current_state：本群必须显示“已封禁”，不能跟着写“未确认”。
        self.assertEqual(rows[-1001]['current_state'], 'banned')
        self.assertEqual(rows[-2002]['status'], 'unknown')
        self.assertEqual(rows[-2002]['current_state'], 'unknown')
        self.assertEqual(rows[-2002]['error_type'], 'total_timeout')
        self.assertEqual(rows[-3003]['stage'], 'ban_task')
        self.assertIn('未确认', ' '.join(result.notes))
        self.assertEqual(int(result), 0)   # 未确认不等于已封禁


class CrossGroupTimeoutTests(unittest.IsolatedAsyncioTestCase):
    """单个群等锁/悬挂时，整轮回执仍要按时产出并标注未确认。"""

    def build(self, hang_chat=-2002):
        calls = []

        async def ensure_ban(bot, chat_id, user_id, **kwargs):
            calls.append(('ban', chat_id))
            if chat_id == hang_chat:
                await asyncio.sleep(3600)
            return True

        async def cleanup(bot, chat_id, user_id):
            return {'known': 0, 'accepted': 0, 'failed': 0, 'unknown': 0}

        ns = load_functions('ban_user_everywhere', 'moderation_lock')
        ns.update(
            asyncio=asyncio, time=__import__('time'),
            config={'trusted': []},
            settings=types.SimpleNamespace(save=lambda *a, **k: None),
            atomic_write=lambda *a, **k: None,
            fast_track=types.SimpleNamespace(remove=lambda *a, **k: None),
            ROOT=Path('.'), FAST_TRACK={}, RECENTLY_UNBANNED={}, UNBAN_CHALLENGES={},
            pending={}, timers={}, save_state=lambda: None,
            USER_INFO_CACHE={}, add_banned_user=lambda **k: None,
            group_control=types.SimpleNamespace(states={
                -1001: {'title': 'Source'}, -2002: {'title': 'Hung'},
                -3003: {'title': 'Fine'}}),
            cross_group_slots=asyncio.Semaphore(8),
            moderation_locks={},
            ensure_permanent_ban=ensure_ban,
            purge_user_messages=cleanup,
            observability=None,
            CROSS_BAN_GROUP_TIMEOUT=0.05,
            logger=types.SimpleNamespace(warning=lambda *a, **k: None,
                                         info=lambda *a, **k: None),
        )
        return ns, calls

    async def test_hung_group_is_marked_unknown_without_blocking_others(self):
        ns, calls = self.build()
        member = types.SimpleNamespace(status='kicked', until_date=None)
        bot = types.SimpleNamespace(get_chat_member=AsyncMock(return_value=member))
        started = __import__('time').monotonic()
        result = await ns['ban_user_everywhere'](
            42, 'hit', bot, chat_id=-1001, chat_title='Source',
            skip_chat_ids={-1001}, persist_record=False)
        elapsed = __import__('time').monotonic() - started
        rows = {row['chat_id']: row for row in result.rows}
        self.assertLess(elapsed, 2.0)          # 不会被悬挂群拖住 45 秒
        self.assertEqual(rows[-2002]['status'], 'unknown')
        self.assertEqual(rows[-2002]['error_type'], 'TimeoutError')
        self.assertEqual(rows[-3003]['status'], 'confirmed')
        self.assertEqual(rows[-1001]['status'], 'confirmed')  # 源群只回查、不重复封禁
        self.assertNotIn(-1001, [chat for name, chat in calls if name == 'ban'])
        self.assertIn(-3003, [chat for name, chat in calls if name == 'ban'])

    async def test_exhausted_concurrency_slots_are_bounded(self):
        # #1831/#1833 的 45 秒无逐群结果：并发槽若被占满，等待不能没有上限。
        ns, calls = self.build()
        ns['cross_group_slots'] = asyncio.Semaphore(1)
        await ns['cross_group_slots'].acquire()
        member = types.SimpleNamespace(status='kicked', until_date=None)
        bot = types.SimpleNamespace(get_chat_member=AsyncMock(return_value=member))
        try:
            started = __import__('time').monotonic()
            result = await ns['ban_user_everywhere'](
                42, 'hit', bot, chat_id=-1001, chat_title='Source',
                skip_chat_ids={-1001}, persist_record=False)
            self.assertLess(__import__('time').monotonic() - started, 2.0)
        finally:
            ns['cross_group_slots'].release()
        rows = {row['chat_id']: row['status'] for row in result.rows}
        self.assertEqual(rows[-2002], 'unknown')
        self.assertEqual(rows[-3003], 'unknown')

    def test_group_timeout_budget_is_bounded(self):
        tree = ast.parse(APP.read_text())
        node = next(n for n in tree.body
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == 'ban_user_everywhere')
        src = ast.unparse(node)
        self.assertIn('CROSS_BAN_GROUP_TIMEOUT', src)
        self.assertIn('asyncio.wait_for(_ban_one', src)


class CardUpdateTests(unittest.IsolatedAsyncioTestCase):
    def build(self):
        calls = []

        async def fake_send(**kwargs):
            calls.append(kwargs)
            return types.SimpleNamespace(message_id=kwargs['edit_msg_id'], seq=kwargs['seq'])

        ns = load_functions('update_ban_progress', 'update_ban_result')
        ns.update(send_audit_log=fake_send,
                  logger=types.SimpleNamespace(warning=lambda *a, **k: None))
        return ns, calls

    async def test_progress_and_final_edit_reuse_the_same_card(self):
        ns, calls = self.build()
        log_msg = types.SimpleNamespace(message_id=9, seq=1823)
        chat = types.SimpleNamespace(id=-1001, title='Detected Group')
        user = types.SimpleNamespace(id=42)
        outcome = {'trigger_scene': '发言'}
        await ns['update_ban_progress'](None, log_msg, chat, user, 'reason', 'text', outcome, 4)
        await ns['update_ban_result'](None, log_msg, chat, user, 'reason', 'text', outcome, [1, 2])
        self.assertEqual(len(calls), 2)
        self.assertEqual([c['edit_msg_id'] for c in calls], [9, 9])
        self.assertTrue(all(c['edit_only'] for c in calls))
        self.assertEqual([c['seq'] for c in calls], [1823, 1823])
        self.assertIn('其余 4 个群组处置中', calls[0]['result_text'])
        self.assertNotIn('action_receipt', calls[0])
        self.assertEqual(calls[1]['result_text'], '')
        self.assertEqual(calls[1]['action_receipt'], [1, 2])

    async def test_missing_audit_message_skips_both_edits(self):
        ns, calls = self.build()
        chat = types.SimpleNamespace(id=-1001, title='Detected Group')
        user = types.SimpleNamespace(id=42)
        self.assertIsNone(await ns['update_ban_progress'](None, None, chat, user, 'r', 't', {},
                                                          4))
        self.assertIsNone(await ns['update_ban_result'](None, None, chat, user, 'r', 't', {},
                                                        [1]))
        self.assertEqual(calls, [])


class EditOnlySourceTests(unittest.TestCase):
    def test_edit_only_never_resends_the_card(self):
        tree = ast.parse(APP.read_text())
        node = next(n for n in tree.body
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == 'send_audit_log')
        src = ast.unparse(node)
        self.assertIn('if edit_only:', src)
        self.assertIn('return None', src)


class DelayHandlingTests(unittest.TestCase):
    def test_progress_threshold_is_short(self):
        tree = ast.parse(APP.read_text())
        value = next(node.value.value for node in tree.body
                     if isinstance(node, ast.Assign)
                     and any(getattr(t, 'id', '') == 'CROSS_BAN_NOTICE_DELAY' for t in node.targets))
        self.assertLessEqual(value, 2.0)
        self.assertGreater(value, 0)


if __name__ == '__main__':
    unittest.main()
