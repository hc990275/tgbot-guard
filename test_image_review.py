"""图片视觉审核：转写文本复用本地词库，只有词库命中才自动封禁。"""
import ast
import asyncio
import html as _html
import re
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import image_review
import notification_format

SOURCE = Path(__file__).with_name('app.py').read_text('utf-8')
TREE = ast.parse(SOURCE)


def load(ns, *names):
    nodes = [node for node in TREE.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(nodes) == len(names), (names, [getattr(n, 'name', '?') for n in nodes])
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<image-review>', 'exec'), ns)
    return ns


class Photo(NS):
    pass


class FileHandle:
    def __init__(self, payload=b'\xff\xd8fakejpeg'):
        self.payload = payload

    async def download_as_bytearray(self):
        return bytearray(self.payload)


class Bot:
    def __init__(self, payload=b'\xff\xd8fakejpeg', fail=False):
        self.payload = payload
        self.fail = fail
        self.files = []

    async def get_file(self, file_id):
        self.files.append(file_id)
        if self.fail:
            raise RuntimeError('download failed')
        return FileHandle(self.payload)


def photo(unique='u1', size=120_000):
    return Photo(file_id='f-' + unique, file_unique_id=unique, file_size=size,
                 width=800, height=600)


def message(unique='u1', caption='', group=None):
    return NS(photo=[photo(unique)], caption=caption, media_group_id=group,
              from_user=NS(id=777), message_id=501, chat=NS(id=-1001, title='甲群'))


def review_ns(ai_data=None, hit='', rate_limit=20):
    ns = dict(re=re, image_review=image_review,
              IMAGE_REVIEW_PER_MINUTE=rate_limit,
              local_hit=lambda text: hit,
              check_fast_ad_patterns=lambda *a, **kw: (False, ''),
              ai_json=AsyncMock(return_value=ai_data),
              logger=Mock())
    return load(ns, 'review_image_message')


def verdict(is_ad=True, text='加入群每天赚3000', evidence='赚3000', reason='收益承诺'):
    return {'is_ad': is_ad, 'image_text': text, 'evidence': evidence, 'reason': reason}


class ModuleTests(unittest.TestCase):
    def setUp(self):
        image_review.cache_clear()
        image_review.rate_reset()
        image_review._seen_groups.clear()

    def test_picks_largest_and_rejects_oversize(self):
        small, big = photo('a', 1000), photo('b', 5000)
        msg = NS(photo=[small, big])
        self.assertEqual(image_review.pick_photo(msg).file_unique_id, 'b')
        huge = NS(photo=[photo('c', image_review.MAX_BYTES + 1)])
        self.assertIsNone(image_review.pick_photo(huge))
        self.assertIsNone(image_review.pick_photo(NS(photo=[])))

    def test_fenced_and_truncated_json_are_parsed(self):
        fenced = '```json\n{"is_ad": true, "image_text": "赚3000"}\n```'
        self.assertTrue(image_review.verdict_from_text(fenced)['is_ad'])
        loose = 'prefix {"is_ad": false} suffix'
        self.assertFalse(image_review.verdict_from_text(loose)['is_ad'])
        self.assertFalse(image_review.verdict_from_text('not json')['ok'])

    def test_verdict_requires_boolean_is_ad(self):
        self.assertTrue(image_review.verdict_ok({'is_ad': True}))
        self.assertFalse(image_review.verdict_ok({'is_ad': 'true'}))
        self.assertFalse(image_review.verdict_ok(None))

    def test_evidence_must_be_substring_of_transcription(self):
        self.assertTrue(image_review.evidence_in_image('赚3000', '加入群\n每天赚3000 '))
        self.assertFalse(image_review.evidence_in_image('保证回本', '加入群每天赚3000'))
        self.assertFalse(image_review.evidence_in_image('', '加入群每天赚3000'))

    def test_cache_ttl_and_album_dedupe(self):
        image_review.cache_put('k', {'ok': True, 'is_ad': True})
        self.assertIsNotNone(image_review.cache_get('k'))
        image_review._cached['k'] = ({'ok': True}, 0)
        self.assertIsNone(image_review.cache_get('k'))
        self.assertFalse(image_review.group_seen('g1'))
        self.assertTrue(image_review.group_seen('g1'))
        self.assertFalse(image_review.group_seen(None))

    def test_rate_limit_counts_per_minute(self):
        image_review.rate_reset()
        self.assertFalse(image_review.rate_limited(2))
        self.assertFalse(image_review.rate_limited(2))
        self.assertTrue(image_review.rate_limited(2))
        self.assertFalse(image_review.rate_limited(0))


class ReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        image_review.cache_clear()
        image_review.rate_reset()
        image_review._seen_groups.clear()

    async def test_local_library_hit_allows_auto_ban(self):
        ns = review_ns(ai_data=verdict(), hit='命中关键词「日赚3000」')
        info = await ns['review_image_message'](Bot(), message('local'))
        self.assertEqual(info['state'], 'ad_local')
        self.assertIn('日赚3000', info['hit'])

    async def test_model_only_verdict_goes_to_human(self):
        ns = review_ns(ai_data=verdict())
        info = await ns['review_image_message'](Bot(), message('suspect'))
        self.assertEqual(info['state'], 'suspect')
        self.assertEqual(info['evidence'], '赚3000')

    async def test_unverifiable_evidence_is_dropped(self):
        ns = review_ns(ai_data=verdict(evidence='保证回本'))
        info = await ns['review_image_message'](Bot(), message('badevidence'))
        self.assertEqual(info['state'], 'suspect')
        self.assertEqual(info['evidence'], '')

    async def test_clean_image_passes(self):
        ns = review_ns(ai_data=verdict(is_ad=False, text='今天天气不错', evidence=''))
        info = await ns['review_image_message'](Bot(), message('clean'))
        self.assertEqual(info['state'], 'clear')

    async def test_model_failure_is_not_clear(self):
        ns = review_ns(ai_data=None)
        info = await ns['review_image_message'](Bot(), message('noverdict'))
        self.assertEqual(info['state'], 'incomplete')
        self.assertIn('未完成', info['note'])

    async def test_download_failure_is_not_clear(self):
        ns = review_ns(ai_data=verdict())
        info = await ns['review_image_message'](Bot(fail=True), message('dlfail'))
        self.assertEqual(info['state'], 'incomplete')

    async def test_cache_avoids_second_model_call(self):
        ns = review_ns(ai_data=verdict(), hit='命中关键词「赚3000」')
        bot = Bot()
        first = await ns['review_image_message'](bot, message('cache'))
        second = await ns['review_image_message'](bot, message('cache'))
        self.assertEqual(ns['ai_json'].await_count, 1)
        self.assertEqual(len(bot.files), 1)
        self.assertEqual(first['state'], second['state'])
        self.assertTrue(second['reused'])

    async def test_album_second_photo_is_skipped(self):
        ns = review_ns(ai_data=verdict())
        first = await ns['review_image_message'](Bot(), message('a1', group='album1'))
        second = await ns['review_image_message'](Bot(), message('a2', group='album1'))
        self.assertEqual(first['state'], 'suspect')
        self.assertEqual(second['state'], 'album_skipped')

    async def test_rate_limit_blocks_review(self):
        ns = review_ns(ai_data=verdict(), rate_limit=1)
        first = await ns['review_image_message'](Bot(), message('r1'))
        second = await ns['review_image_message'](Bot(), message('r2'))
        self.assertEqual(first['state'], 'suspect')
        self.assertEqual(second['state'], 'incomplete')
        self.assertIn('上限', second['note'])

    async def test_no_photo_is_not_reviewed(self):
        ns = review_ns(ai_data=verdict())
        info = await ns['review_image_message'](Bot(), NS(photo=None))
        self.assertEqual(info['state'], 'none')
        ns['ai_json'].assert_not_called()


class HandlerWiringTests(unittest.TestCase):
    """静态断言：图片命中本地词库的处置路径与人工卡片必须存在。"""

    def test_auto_ban_path_uses_local_library_cause(self):
        self.assertIn("cause='词库规则 · 图片文字'", SOURCE)
        self.assertIn("state') == 'ad_local'", SOURCE)
        self.assertIn('direct_ban=True', SOURCE)

    def test_suspect_card_is_manual_only(self):
        self.assertIn('图片疑似广告 · 待人工确认', SOURCE)
        self.assertIn('本地词库未命中，未自动处罚', SOURCE)


class CardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sent = []

        sent = self.sent

        class CardBot:
            async def forward_message(self, **kwargs):
                return NS(message_id=9001)

            async def send_message(self, chat_id, text, **kwargs):
                sent.append(text)
                return NS(message_id=1)

        self.ns = dict(
            _html=_html, notification_format=notification_format, time=__import__('time'),
            config={'log_channel': '@log'}, observability=None,
            review_diagnostics=NS(message_type=lambda msg: 'photo',
                                  describe=lambda d: 'fixture',
                                  profile_insufficient_only=lambda d: False,
                                  profile_metadata=lambda routing: {}),
            INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={},
            user_profile_link=lambda uid, username, name: f'<b>{name}</b>',
            _display_identity=lambda uid, username, name: (name or '用户', '@' + username if username else '无用户名'),
            CardBot=CardBot,
            logger=Mock())
        load(self.ns, 'report_incomplete_review', 'report_image_suspect')

    async def test_suspect_card_shows_transcription_and_manual_footer(self):
        info = {'image_text': '加入群每天赚3000 <b>', 'evidence': '赚3000',
                'reason': '收益承诺招引'}
        await self.ns['report_image_suspect'](self.ns['CardBot'](), -1001, 777, info,
                                             msg=message('card'), routing={})
        card = self.sent[0]
        self.assertIn('图片疑似广告 · 待人工确认', card)
        self.assertIn('加入群每天赚3000 &lt;b&gt;', card)
        self.assertIn('赚3000', card)
        self.assertIn('本地词库未命中，本次未自动处罚', card)
        self.assertNotIn('未识别', card)

    async def test_plain_incomplete_card_keeps_old_wording(self):
        await self.ns['report_incomplete_review'](
            self.ns['CardBot'](), -1001, 777, '网络抖动', msg=message('plain'), diagnostics=())
        card = self.sent[0]
        self.assertIn('未识别 · 待人工检查', card)
        self.assertIn('本次未自动处罚，请人工检查。', card)


if __name__ == '__main__':
    unittest.main()
