"""定时群报、记录与 HTML 分片的离线测试（不联网、不调模型）。"""
import ast
import html
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import chat_digest
import chat_log

SOURCE = Path(__file__).with_name('app.py').read_text('utf-8')
TREE = ast.parse(SOURCE)


def load(ns, *names):
    nodes = [node for node in TREE.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(nodes) == len(names), (names, [getattr(n, 'name', '?') for n in nodes])
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<chat>', 'exec'), ns)
    return ns


class LogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def user(self, uid, name, username=''):
        return NS(id=uid, full_name=name, username=username)

    def test_clear_removes_data_and_resets_window(self):
        now = datetime(2026, 12, 6, 20, tzinfo=chat_log.BJ).timestamp()
        chat_log.record(self.root, -100, '群', self.user(7, '甲'), '内容', ts=now - 1)
        chat_log.save_hourly(self.root, -100, 1700000000, {'topics': []})
        removed = chat_log.clear(self.root, -100, until=now, report_done='2026-12-06-20')
        self.assertTrue(removed)
        self.assertEqual(chat_log.day_records(self.root, -100, since=1), [])
        self.assertEqual(chat_log.window_start(self.root, -100), now)
        self.assertEqual(chat_log.load_state(self.root, -100)['report_done'], '2026-12-06-20')

    def test_report_window_excludes_messages_before_clear(self):
        chat_log.record(self.root, -100, '群', self.user(7, '甲'), '清理前',
                        ts=1000.0)
        chat_log.save_state(self.root, -100, window_start=2000.0)
        chat_log.record(self.root, -100, '群', self.user(7, '甲'), '清理后',
                        ts=3000.0)
        rows = chat_log.day_records(self.root, -100)
        self.assertEqual([row['text'] for row in rows], ['清理后'])


class ReportFormatTests(unittest.TestCase):
    def test_plain_report_has_no_code_block(self):
        parts = chat_digest.split_parts('这是**普通**群报，含 `inline` 代码。')
        self.assertEqual(len(parts), 1)
        self.assertNotIn('<pre>', parts[0])
        self.assertIn('<b>普通</b>', parts[0])
        self.assertIn('<code>inline</code>', parts[0])

    def test_code_fence_becomes_pre_with_language(self):
        parts = chat_digest.split_parts('示例：\n```py\nprint(1)\n```\n完成。')
        joined = '\n'.join(parts)
        self.assertIn('<pre><code class="language-python">print(1)</code></pre>', joined)

    def test_prose_in_fence_is_not_rendered_as_code(self):
        parts = chat_digest.split_parts('```\n这一段只是普通说明文字，没有代码。\n```')
        self.assertIn('<blockquote>', parts[0])
        self.assertNotIn('<pre>', parts[0])

    def test_long_report_splits_under_limit_and_keeps_fences_closed(self):
        body = '```py\n' + '\n'.join(f'print({i})' for i in range(2000)) + '\n```'
        parts = chat_digest.split_parts(body)
        self.assertGreater(len(parts), 1)
        for part in parts:
            self.assertLessEqual(len(part), 3900)
        for part in parts:
            self.assertEqual(part.count('<pre>'), part.count('</pre>'))
            self.assertTrue(part.rstrip().endswith('</code></pre>'))

    def test_html_is_escaped(self):
        parts = chat_digest.split_parts('对比 a<b 与 <script>')
        self.assertIn('&lt;script&gt;', parts[0])


class DigestTests(unittest.TestCase):
    def rows(self):
        return [
            {'msg_id': 1, 'ts': 1764444600, 'name': '甲', 'username': 'jia', 'role': 'user', 'text': '讨论 A'},
            {'msg_id': 2, 'ts': 1764444660, 'name': '乙', 'username': '', 'role': 'user', 'text': '反对 A'},
            {'msg_id': 3, 'ts': 1764444720, 'name': '机器人', 'username': '', 'role': 'bot', 'text': '给出结论'},
        ]

    def test_records_keep_speaker_attribution(self):
        text = chat_digest.render_records(self.rows())
        self.assertIn('甲(@jia)：讨论 A', text)
        self.assertIn('乙：反对 A', text)
        self.assertIn('机器人：给出结论', text)

    def test_hourly_and_daily_prompts_carry_attribution(self):
        hourly = chat_digest.hourly_messages('测试群', self.rows())
        self.assertIn('甲(@jia)：讨论 A', hourly[-1]['content'])
        self.assertIn('JSON', hourly[0]['content'])
        daily = chat_digest.daily_messages('测试群', self.rows(),
                                           [{'digest_filter_version': chat_digest.DIGEST_FILTER_VERSION,
                                             'source_message_ids': [1, 2],
                                             'topics': [{'topic': 'A 方案', 'who': ['甲'],
                                                         'summary': '仍在讨论'}],
                                             'open_questions': ['是否上线']}])
        user = daily[-1]['content']
        self.assertIn('A 方案（甲）', user)
        self.assertIn('是否上线', user)
        self.assertIn('甲(@jia)：讨论 A', user)

    def test_daily_prompt_forbids_code_blocks_and_tables(self):
        system = chat_digest.daily_messages('群', self.rows(), [])[0]['content']
        self.assertIn('不要代码块', system)
        self.assertIn('不要表格', system)

    def test_parse_hourly_falls_back_to_raw_text(self):
        parsed = chat_digest.parse_hourly('不是 JSON 的总结', 123)
        self.assertEqual(parsed['ts'], 123)
        self.assertEqual(parsed['raw'], '不是 JSON 的总结')

    def test_daily_excludes_old_and_later_flagged_hourly_inputs(self):
        def summary(text, ids):
            return {'topics': [{'topic': text}], 'source_message_ids': ids}
        version = {'digest_filter_version': chat_digest.DIGEST_FILTER_VERSION}
        hourly = [summary('未经筛选的旧小结', [1]),
                  {**summary('后来判广告的小结', [1, 999]), **version},
                  {**summary('有效的小时讨论', [2]), **version}]
        payload = chat_digest.daily_messages('测试群', self.rows(), hourly)[1]['content']
        self.assertIn('有效的小时讨论', payload)
        self.assertNotIn('未经筛选', payload)
        self.assertNotIn('后来判广告', payload)

    def test_daily_input_budget_leaves_room_for_later_hours(self):
        first = self.rows()[0]
        later = {**first, 'ts': first['ts'] + 3600 * 5, 'text': '下午讨论'}
        text = chat_digest.render_records([first] * 100 + [later], budget=100, spread=True)
        self.assertLessEqual(len(text), 100)
        self.assertIn('讨论 A', text)
        self.assertIn('下午讨论', text)


class DigestFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.group = NS(id=-1001, type='supergroup', title='测试群')
        self.user = NS(id=7, full_name='甲', username='jia')
        self.model = AsyncMock(return_value='讨论了 A 与 B。')
        self.bot = NS(send_message=AsyncMock())
        self.cutoff = datetime(2026, 12, 6, 20, tzinfo=chat_log.BJ)
        self.excluded = set()
        self.trace = NS(exclude_digest_update=Mock(return_value=False), digest_exclusions=lambda: self.excluded.copy())
        self.ns = load(dict(ROOT=self.root, logger=Mock(), chat_log=chat_log,
                            chat_digest=chat_digest, generate_digest_text=self.model,
                            timedelta=timedelta, _html=html, trace_store=self.trace,
                            BANNED_USERS={}, pending={}, local_hit=lambda text: '测试推广词' in text,
                            group_control=NS(enabled=lambda cid: cid == -1001,
                                states={'-1001': {'enabled': True, 'title': '测试群'}})),
                       'digest_record_excluded', 'filter_digest_records', 'record_digest_message',
                       'chat_enabled_groups', 'run_chat_hourly', 'run_chat_report')

    async def test_mention_reply_and_caption_only_append_group_events(self):
        for mid, text, caption, reply in [(1, '@fixture_bot 查一下新闻', '', None),
                                           (2, '接着说', '', NS(message_id=99, from_user=NS(id=999))),
                                           (3, '', '图片说明', None)]:
            msg = NS(message_id=mid, text=text, caption=caption, reply_to_message=reply,
                     reply_text=AsyncMock(), delete=AsyncMock(), sender_chat=None)
            update = NS(effective_chat=self.group, effective_user=self.user, effective_message=msg)
            await self.ns['record_digest_message'](update, NS(bot=self.bot))
            msg.reply_text.assert_not_awaited()
            msg.delete.assert_not_awaited()
        rows = chat_log.day_records(self.root, self.group.id, since=1)
        self.assertEqual([(r['text'], r['reply_to']) for r in rows],
                         [('@fixture_bot 查一下新闻', 0), ('接着说', 99), ('图片说明', 0)])
        self.assertTrue(all(r['user_id'] == 7 and r['role'] == 'user' for r in rows))
        self.assertFalse((chat_log.chat_dir(self.root, self.group.id) / 'users').exists())
        self.model.assert_not_awaited()
        self.bot.send_message.assert_not_awaited()

    async def test_private_disabled_and_channel_senders_not_logged(self):
        for group, sender in [(NS(id=7, type='private'), None),
                              (NS(id=-2002, type='group'), None), (self.group, NS(id=-3))]:
            msg = NS(text='@fixture_bot 你好', sender_chat=sender, message_id=10)
            await self.ns['record_digest_message'](
                NS(effective_chat=group, effective_user=self.user, effective_message=msg), None)
        self.assertEqual(list(self.root.iterdir()), [])

    async def test_known_ad_pending_and_blacklist_messages_are_not_stored(self):
        for uid, mid, body in [(7, 1, '已判广告'), (8, 2, '黑名单'), (9, 3, '待复核'), (10, 4, '测试推广词')]:
            self.ns['BANNED_USERS']['8'] = {}
            self.ns['pending']['-1001:9'] = {}
            self.trace.exclude_digest_update.return_value = mid == 1
            update = NS(update_id=mid + 90, effective_chat=self.group, effective_user=NS(id=uid),
                        effective_message=NS(message_id=mid, text=body))
            await self.ns['record_digest_message'](update, NS(bot=self.bot))
        self.assertEqual(chat_log.day_records(self.root, self.group.id, since=1), [])
        self.model.assert_not_awaited()

    def record(self, text, seconds, mid):
        return chat_log.record(self.root, self.group.id, '测试群', self.user, text,
                               msg_id=mid, ts=self.cutoff.timestamp() + seconds)

    async def test_one_nightly_report_covers_full_window_and_preserves_new_arrivals(self):
        cid = self.group.id
        chat_log.save_state(self.root, cid, report_done='2026-12-06-12',
                            report_at=self.cutoff.replace(hour=12).timestamp())
        self.record('早于上一轮的数据', -86401, 1)
        self.record('前一日晚间的话题', -84000, 2)
        self.record('上午的话题', -36000, 3)
        self.record('下午的话题', -5, 4)
        self.record('边界进入下一晚的话题', 0, 5)
        async def send(*_args, **_kwargs):
            self.record('发送期间收到的话题', 42, 6)
        self.bot.send_message.side_effect = send
        await self.ns['run_chat_report'](self.bot, self.cutoff.replace(hour=12))
        await self.ns['run_chat_report'](self.bot, self.cutoff.replace(minute=15))
        self.model.assert_not_awaited()
        await self.ns['run_chat_report'](self.bot, self.cutoff)
        await self.ns['run_chat_report'](self.bot, self.cutoff.replace(minute=2))
        self.model.assert_awaited_once()
        self.bot.send_message.assert_awaited_once()
        self.assertIn('20:00', self.bot.send_message.await_args.args[1])
        payload = self.model.await_args.args[0][-1]['content']
        for included in ('前一日晚间的话题', '上午的话题', '下午的话题'):
            self.assertIn(included, payload)
        self.assertNotIn('早于上一轮', payload)
        self.assertNotIn('下一晚', payload)
        self.assertEqual([r['msg_id'] for r in chat_log.day_records(self.root, cid, since=1)], [5, 6])

    async def test_send_failure_leaves_records_for_retry(self):
        self.record('有价值的话题', -60, 7)
        self.bot.send_message.side_effect = RuntimeError('fixture')
        await self.ns['run_chat_report'](self.bot, self.cutoff)
        self.assertEqual(len(chat_log.day_records(self.root, self.group.id, since=1)), 1)
        self.assertFalse(chat_log.load_state(self.root, self.group.id).get('report_done'))
        self.bot.send_message.side_effect = None
        await self.ns['run_chat_report'](self.bot, self.cutoff.replace(minute=1))
        self.assertEqual(chat_log.day_records(self.root, self.group.id, since=1), [])

    async def test_ads_flagged_while_generating_are_dropped_before_sending(self):
        self.record('稍后被复审识别的内容', -60, 7)
        self.record('正常讨论', -40, 8)
        async def model(*_args, **_kwargs):
            self.excluded.add((self.group.id, 7))
            return '有讨论'
        self.model.side_effect = model
        await self.ns['run_chat_report'](self.bot, self.cutoff)
        self.bot.send_message.assert_not_awaited()
        await self.ns['run_chat_report'](self.bot, self.cutoff.replace(minute=1))
        self.bot.send_message.assert_awaited_once()
        self.assertNotIn('稍后被复审', self.model.await_args.args[0][-1]['content'])

    async def test_no_summary_when_only_ads_or_no_substantive_discussion(self):
        self.record('测试推广词', -60, 7)
        await self.ns['run_chat_report'](self.bot, self.cutoff)
        self.model.assert_not_awaited()
        self.cutoff += timedelta(days=1)
        self.record('签到', -60, 8)
        self.model.return_value = chat_digest.NO_DISCUSSION
        await self.ns['run_chat_report'](self.bot, self.cutoff)
        self.model.assert_awaited_once()
        self.bot.send_message.assert_not_awaited()

    async def test_hourly_digest_is_saved_once_without_sending(self):
        self.record('讨论内容', -5, 10)
        self.record('不应送进模型的广告', -15, 9)
        self.record('当前小时内容', 1, 11)
        self.excluded.add((self.group.id, 9))
        self.model.return_value = '{"topics":[],"notable":["讨论内容"]}'
        for _ in range(2):
            await self.ns['run_chat_hourly'](self.bot, self.cutoff.replace(minute=1))
        self.model.assert_awaited_once()
        payload = self.model.await_args.args[0][-1]['content']
        self.assertIn('讨论内容', payload)
        self.assertNotIn('广告', payload)
        self.assertNotIn('当前小时', payload)
        cached = chat_log.load_hourly(self.root, self.group.id)[0]
        self.assertEqual(cached['source_message_ids'], [10])
        self.assertEqual(cached['notable'], ['讨论内容'])
        self.bot.send_message.assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
