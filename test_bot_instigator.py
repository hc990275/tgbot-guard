"""外部机器人转发消息时，回溯并封禁 @ 它的主导人。"""
import ast
import re
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def func(name):
    return next(n for n in TREE.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


class MentionsExtractionTests(unittest.TestCase):
    def setUp(self):
        ns = {
            're': re,
            'MessageEntity': NS(TEXT_MENTION='text_mention'),
        }
        body = [func('extract_mention_keys')]
        exec(compile(ast.Module(body=body, type_ignores=[]), '<m>', 'exec'), ns)
        self.extract = ns['extract_mention_keys']

    def test_username_mention_lowercased(self):
        self.assertIn('kko8vq_sbot', self.extract('💓 @KKO8VQ_sbot 来活了'))

    def test_text_mention_by_user_id(self):
        msg = NS(entities=[NS(type='text_mention', user=NS(id=987654))])
        self.assertIn('987654', self.extract('你好', msg))

    def test_no_mentions(self):
        self.assertEqual(self.extract('普通消息，没有艾特'), [])


class InstigatorLookupTests(unittest.TestCase):
    def setUp(self):
        self.ns = {
            're': re,
            'time': NS(time=lambda: 1000.0),
            'MessageEntity': NS(TEXT_MENTION='text_mention'),
            'BOT_INSTIGATOR_WINDOW': 5,
            'USER_CHAT_HISTORY': {
                '-100_111': [
                    {'ts': 998.0, 'message_id': 501, 'mentions': ['kko8vq_sbot']},
                ],
                '-100_222': [
                    {'ts': 900.0, 'message_id': 601, 'mentions': ['kko8vq_sbot']},  # 超窗口
                ],
                '-200_333': [
                    {'ts': 999.0, 'message_id': 701, 'mentions': ['kko8vq_sbot']},  # 别的群
                ],
            },
            'USER_GROUP_STATS': {
                '-100_111': {'username': 'boss', 'full_name': 'Boss 哥'},
            },
        }
        body = [func('extract_mention_keys'), func('find_bot_instigator')]
        exec(compile(ast.Module(body=body, type_ignores=[]), '<f>', 'exec'), self.ns)

    def test_finds_recent_instigator_in_same_chat(self):
        result = self.ns['find_bot_instigator'](-100, 'kko8vq_sbot', 9177012565)
        self.assertEqual(result, (111, 501, 'boss', 'Boss 哥'))

    def test_ignores_old_and_other_chat(self):
        self.ns['USER_CHAT_HISTORY']['-100_111'] = []  # 本群无近期 @
        self.assertIsNone(self.ns['find_bot_instigator'](-100, 'kko8vq_sbot', 9177012565))

    def test_ignores_unrelated_bot(self):
        self.assertIsNone(self.ns['find_bot_instigator'](-100, 'other_bot', 123))

    def test_legacy_entry_without_mentions_is_skipped(self):
        self.ns['USER_CHAT_HISTORY']['-100_111'] = [
            {'ts': 999.0, 'text': '@kko8vq_sbot'}]  # 旧格式无 mentions
        self.assertIsNone(self.ns['find_bot_instigator'](-100, 'kko8vq_sbot', 9177012565))

    def test_uses_send_time_not_processing_time(self):
        # 主导人 @ 消息 1000 秒发出、1017 秒才被处理（积压 17 秒）；
        # 机器人转发消息 1001 秒发出。按发送时间只差 1 秒，必须抓到主导人。
        self.ns['USER_CHAT_HISTORY'] = {
            '-100_111': [{'ts': 1017.0, 'sent_ts': 1000.0, 'message_id': 501,
                          'mentions': ['kko8vq_sbot']}],
        }
        result = self.ns['find_bot_instigator'](
            -100, 'kko8vq_sbot', 9177012565, reference_ts=1001.0)
        self.assertEqual(result[0], 111)


class WiringTests(unittest.TestCase):
    def test_history_records_message_id_and_mentions(self):
        src = ast.unparse(func('record_user_group_activity'))
        self.assertIn("'message_id'", src)
        self.assertIn("'mentions'", src)
        self.assertIn("'sent_ts'", src)
        self.assertIn('extract_mention_keys', src)

    def test_bot_interception_traces_instigator(self):
        src = ast.unparse(func('tg_message_handler'))
        self.assertIn('find_bot_instigator', src)
        self.assertIn('reference_ts', src)
        self.assertIn('blacklist_user', src)
        self.assertIn('is_manager', src)
        self.assertIn('BOT_INSTIGATOR_WINDOW', src)

    def test_window_is_five_seconds(self):
        self.assertIn('BOT_INSTIGATOR_WINDOW = 5',
                      Path(__file__).with_name('app.py').read_text('utf-8'))


if __name__ == '__main__':
    unittest.main()
