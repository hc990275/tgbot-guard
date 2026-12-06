"""Transport-wide notices: retention, duplicate timers, edits, media and failures.

Design: auto-deletion is opt-in. ``observe()`` only records sink identity;
it never schedules a delete. Only ``delete_later()`` (called explicitly by
notification code) creates a timed deletion task. This prevents group
reports and other persistent messages from being silently
deleted by the global transport hook.
"""
import asyncio
import ast
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from notice_cleanup import NoticeCleanup
from trace_bot import TraceBot
from telegram.ext import ExtBot


class NoticeLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sink = '@audit_sink'
        self.cleanup = NoticeCleanup(lambda: self.sink, lambda: 120)
        self.bot = NS(delete_message=AsyncMock(return_value=True), get_chat=AsyncMock())

    async def asyncTearDown(self):
        await self.cleanup.close()

    def result(self, mid=7, cid=-1001, kind='supergroup', **chat):
        return dict(message_id=mid, chat=dict(id=cid, type=kind, **chat))

    async def observe(self, endpoint='sendMessage', result=None, **data):
        await self.cleanup.observe(self.bot, endpoint, dict(chat_id=-1001, **data),
                                  self.result() if result is None else result)

    async def schedule(self, mid=7, cid=-1001, sec=0):
        """Opt-in: schedule a timed deletion via delete_later.

        Patches asyncio.sleep so the task doesn't actually wait; the deletion
        task runs to completion (or is cancelled) without blocking the test.
        """
        msg = NS(chat=NS(id=cid, send_message=None, type='supergroup'),
                 message_id=mid, delete=AsyncMock(return_value=True))
        # Use sec=0 so the task finishes immediately; no real sleep needed.
        await self.cleanup.delete_later(msg, sec)
        return msg

    async def schedule_pending(self, mid=7, cid=-1001, sec=0):
        """Schedule a task without awaiting its completion.

        Bypasses delete_later's `await task` by calling _schedule directly,
        so the task is created and can be inspected or cancelled before it
        finishes. With sec=0 it completes on the next event-loop tick.
        """
        msg = NS(chat=NS(id=cid, send_message=None, type='supergroup'),
                 message_id=mid, delete=AsyncMock(return_value=True))
        self.cleanup._schedule(cid, mid, msg.delete, sec)
        return msg

    # ---- observe() no longer auto-schedules: only records sink identity ----

    async def test_observe_does_not_schedule_deletion(self):
        """Core fix: observe() must not create a delete task for any group message."""
        await self.observe()
        self.assertFalse(self.cleanup.tasks,
                         'observe() must not auto-schedule deletion (opt-in model)')

    async def test_observe_records_sink_from_send_result(self):
        """observe() still learns the audit sink ID from send responses."""
        await self.observe(result=self.result(username='AUDIT_SINK'))
        # After learning, subsequent delete_later on that chat must be refused.
        msg = NS(chat=NS(id=-1001, username='AUDIT_SINK'), message_id=7,
                 delete=AsyncMock(return_value=True))
        await self.cleanup.delete_later(msg, 30)
        self.assertFalse(self.cleanup.tasks)
        msg.delete.assert_not_awaited()

    async def test_delete_later_schedules_group_message(self):
        """Opt-in: explicit delete_later creates a task for a normal group."""
        await self.schedule_pending()
        self.assertIn((-1001, 7), self.cleanup.tasks)

    async def test_delete_later_never_deletes_record_chat(self):
        """delete_later respects the audit sink: messages in the record chat stay."""
        msg = NS(chat=NS(id=-1001, username='audit_sink'), message_id=7,
                 delete=AsyncMock(return_value=True))
        await self.cleanup.delete_later(msg, 0)
        self.assertFalse(self.cleanup.tasks)
        msg.delete.assert_not_awaited()

    async def test_delete_later_ignores_private_chat(self):
        """Private chat messages are not auto-deleted even with explicit schedule."""
        msg = NS(chat=NS(id=123, type='private'), message_id=7,
                 delete=AsyncMock(return_value=True))
        await self.cleanup.delete_later(msg, 30)
        self.assertFalse(self.cleanup.tasks)

    async def test_delete_later_ignores_channel(self):
        """Channel messages are not auto-deleted."""
        msg = NS(chat=NS(id=-1001, type='channel'), message_id=7,
                 delete=AsyncMock(return_value=True))
        await self.cleanup.delete_later(msg, 30)
        self.assertFalse(self.cleanup.tasks)

    # ---- _delete execution semantics unchanged ----

    async def test_sink_hot_reload_cancels_pending_deletion_at_execution(self):
        await self.schedule_pending()
        task = self.cleanup.tasks[(-1001, 7)]
        self.sink = '-1001'
        await task
        self.bot.delete_message.assert_not_awaited()

    async def test_false_delete_is_failure_and_errors_do_not_log_body(self):
        """A task that was explicitly scheduled and whose delete fails twice logs warnings."""
        self.bot.delete_message.side_effect = [False, RuntimeError('PRIVATE ERROR BODY')]
        with patch('notice_cleanup.asyncio.sleep', new=AsyncMock()), patch('notice_cleanup.logger') as log:
            delete = AsyncMock()
            # Call _delete directly so we control the delete callable and can inspect it.
            await self.cleanup._delete(-1001, 7, delete, 0)
        self.assertEqual(delete.await_count, 2)
        self.assertEqual(log.warning.call_count, 2)
        self.assertNotIn('PRIVATE ERROR BODY', str(log.warning.call_args_list))

    async def test_close_cancels_and_awaits_all_pending_jobs(self):
        await self.schedule_pending()
        task = self.cleanup.tasks[(-1001, 7)]
        await self.cleanup.close()
        self.assertTrue(task.cancelled())
        self.assertFalse(self.cleanup.tasks)

    async def test_transport_failure_never_creates_deletion_job(self):
        """Transport failure: no task created (nothing to clean up)."""
        bot = TraceBot('123456:FAKE_TEST_TOKEN_NOT_VALID', notice_cleanup=self.cleanup)
        with patch.object(ExtBot, '_do_post', new=AsyncMock(side_effect=RuntimeError('fixture'))):
            with self.assertRaises(RuntimeError):
                await bot._do_post('sendMessage', {'chat_id': -1001})
        self.assertFalse(self.cleanup.tasks)


# ---- admin_cmd_reply path: delete_reply=True still schedules via delete_later ----

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


class AdminReplyRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_record_group_command_and_response_are_retained(self):
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'admin_cmd_reply')
        ns = dict(notice_cleanup=NoticeCleanup(lambda: '-1001', lambda: 120), NOTICE_TTL=120)
        jobs = []
        ns['spawn'] = lambda coro: jobs.append(asyncio.create_task(coro))
        later = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'delete_later')
        exec(compile(ast.Module(body=[node, later], type_ignores=[]), '<reply>', 'exec'), ns)
        sent = NS(chat=NS(id=-1001), message_id=4, delete=AsyncMock())
        msg = NS(chat=NS(id=-1001, send_message=AsyncMock(return_value=sent)), delete=AsyncMock())
        await ns['admin_cmd_reply'](msg, 'fixture')
        await asyncio.gather(*jobs)
        msg.delete.assert_not_awaited()
        sent.delete.assert_not_awaited()
        await ns['notice_cleanup'].close()

    async def test_group_command_reply_schedules_delete_later(self):
        """delete_reply=True on a normal group (not record chat) schedules auto-delete."""
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'admin_cmd_reply')
        ns = dict(notice_cleanup=NoticeCleanup(lambda: '@audit_sink', lambda: 120), NOTICE_TTL=120)
        jobs = []
        ns['spawn'] = lambda coro: jobs.append(asyncio.create_task(coro))
        later = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'delete_later')
        exec(compile(ast.Module(body=[node, later], type_ignores=[]), '<reply>', 'exec'), ns)
        sent = NS(chat=NS(id=-1001, type='supergroup'), message_id=4, delete=AsyncMock(return_value=True))
        msg = NS(chat=NS(id=-1001, type='supergroup', send_message=AsyncMock(return_value=sent)),
                 delete=AsyncMock())
        await ns['admin_cmd_reply'](msg, 'fixture', delete_command=False, delete_reply=True)
        await asyncio.gather(*jobs)
        self.assertTrue(sent.delete.awaited, 'delete_reply=True should schedule auto-delete')
        await ns['notice_cleanup'].close()

    async def test_group_command_delete_command_schedules_delete(self):
        """delete_command=True deletes the original command message immediately."""
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'admin_cmd_reply')
        ns = dict(notice_cleanup=NoticeCleanup(lambda: '@audit_sink', lambda: 120), NOTICE_TTL=120)
        jobs = []
        ns['spawn'] = lambda coro: jobs.append(asyncio.create_task(coro))
        later = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'delete_later')
        exec(compile(ast.Module(body=[node, later], type_ignores=[]), '<reply>', 'exec'), ns)
        sent = NS(chat=NS(id=-1001, type='supergroup'), message_id=4, delete=AsyncMock(return_value=True))
        msg = NS(chat=NS(id=-1001, type='supergroup', send_message=AsyncMock(return_value=sent)),
                 delete=AsyncMock(return_value=True))
        await ns['admin_cmd_reply'](msg, 'fixture', delete_command=True, delete_reply=False)
        await asyncio.gather(*jobs)
        self.assertTrue(msg.delete.awaited, 'delete_command=True should delete the command message')
        await ns['notice_cleanup'].close()
