import asyncio
import html
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import review_diagnostics as diag
from test_audit_repairs import load

class DiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def test_message_types(self):
        for field,label in [('text','文字'),('sticker','贴纸'),('photo','图片'),('voice','语音'),('video','视频'),('document','文件')]:
            self.assertIn(label,diag.message_type(NS(**{field:'fixture'})))
        self.assertIn('富文本',diag.message_type(NS(api_kwargs={'rich_message':{'blocks':[]}})))
        self.assertIn('附说明',diag.message_type(NS(photo=[1],caption='fixture')))

    async def test_context_isolation(self):
        async def worker(code):
            token=diag.reset()
            try:
                diag.record(code,'test')
                await asyncio.sleep(0)
                return diag.snapshot()
            finally:diag.restore(token)
        a,b=await asyncio.gather(worker('invalid_response'),worker('profile_read_failed'))
        self.assertEqual(a[0][0],'invalid_response');self.assertEqual(b[0][0],'profile_read_failed')

    async def test_card_has_type_reason_and_goes_to_log_channel_without_body(self):
        bot=NS(send_message=AsyncMock(return_value=NS(message_id=5)),
               forward_message=AsyncMock(return_value=NS(message_id=9001)))
        ns=dict(logger=NS(warning=lambda *a:None),time=NS(monotonic=lambda:1000,time=lambda:1000),INCOMPLETE_REVIEW_ALERTS={},
                INCOMPLETE_REVIEW_MESSAGES={},_html=html,
                config={'admin_tg_id':99,'log_channel':'@sink'},
                InlineKeyboardMarkup=lambda rows: NS(inline_keyboard=rows),
                observability=NS(current_id=lambda:'abc123',mark_review=Mock()))
        load(ns,'report_incomplete_review')
        msg=NS(message_id=66229,chat=NS(id=-1003888375175,username=None),sticker=object(),text=None)
        await ns['report_incomplete_review'](bot,-1003888375175,42,'fixture',msg=msg,
            diagnostics=(('content_insufficient','text',''),))
        args=bot.send_message.call_args
        self.assertIn('未识别',args.args[1]);self.assertIn('贴纸',args.args[1]);self.assertIn('内容不足',args.args[1]);self.assertIn('66229',args.args[1])
        self.assertEqual(args.args[0],'@sink')
        self.assertEqual(args.kwargs['reply_to_message_id'],9001)
        labels=[b.text for row in args.kwargs['reply_markup'].inline_keyboard for b in row]
        self.assertEqual(labels, ['仅复审 · 不处罚不入库', '复审并处置 · 违规则删封',
                                  '加黑 · 移白并全群封禁', '加白 · 移黑并全群解封'])
        self.assertNotIn(99,[call.args[0] for call in bot.send_message.call_args_list])
        self.assertIn('未自动处罚',args.args[1])

    def test_text_insufficiency_detail_labels(self):
        self.assertIn('没有可审核文字', diag.describe((('content_insufficient','text','empty_text'),)))
        self.assertIn('不足2个字符', diag.describe((('content_insufficient','text','text_too_short'),)))
        # 明细只写原因类别，不带正文。
        self.assertNotIn('SENSITIVE', diag.describe((('content_insufficient','text','empty_text'),)))

    async def test_notification_distinguishes_submitted_from_read_failure(self):
        import time
        ns = dict(logger=Mock(), time=time, INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={},
                  _html=html, config={'log_channel': '@sink'},
                  observability=NS(current_id=lambda: None))
        load(ns, 'report_incomplete_review')
        bot = NS(send_message=AsyncMock())
        for index, state in enumerate(('read', 'failed', 'cached')):
            await ns['report_incomplete_review'](bot, -1, index, 'fixture',
                routing=dict(nickname_checked=True, bio_checked=state != 'failed', profile_read_state=state))
            card = bot.send_message.call_args.args[1]
            self.assertIn('昵称已送检', card)
            self.assertIn('简介读取失败' if state == 'failed' else '简介已送检', card)
            if state == 'failed':
                self.assertNotIn('简介已送检', card)

    def test_notification_does_not_infer_submission_or_accept_arbitrary_labels(self):
        import notification_format as fmt
        self.assertIn('简介未送检', fmt.review_status(dict(profile_read_state='read')))
        card = fmt.review_status(dict(nickname_checked='true', bio_checked='true', profile_read_state='<b>secret</b>'))
        self.assertIn('昵称未送检', card)
        self.assertNotIn('secret', card)
