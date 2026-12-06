"""泛化词防护：频道 / 交流群 / 群组这类通用词不当广告特征词，也不参与命中。"""
import ast
import re
import unittest
from pathlib import Path

import kw_candidates

SOURCE = Path(__file__).with_name('app.py').read_text('utf-8')
TREE = ast.parse(SOURCE)


def load(ns, *names):
    nodes = [node for node in TREE.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(nodes) == len(names), (names, [getattr(n, 'name', '?') for n in nodes])
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<generics>', 'exec'), ns)
    return ns


def app_ns(keywords=None, name_keywords=None, bio_keywords=None):
    return dict(
        re=re, kw_candidates=kw_candidates,
        config={'keywords': keywords or [], 'phrases': [],
                'name_keywords': name_keywords or [], 'bio_keywords': bio_keywords or []},
        squash=lambda s: re.sub(r'\s+', '', str(s or '')).lower(),
        normalize_cn=lambda s: re.sub(r'\s+', '', str(s or '')).lower(),
        _strip_fillers=lambda s: s,
    )


class SanitizeTests(unittest.TestCase):
    def test_generic_community_words_are_not_learned(self):
        for word in ('频道', '交流频道', '交流群', '群组', '群聊', '私聊',
                     '欢迎加入交流群', '订阅关注频道', '专属机器人留言'):
            with self.subTest(word=word):
                self.assertEqual(kw_candidates.sanitize(word), '',
                                 f'{word} 属于正常简介也会写的泛化词')
                self.assertTrue(kw_candidates.is_generic(word), word)

    def test_specific_ad_phrases_still_pass(self):
        for word in ('收米一天八九千', '加频道领福利', '日赚五百起'):
            with self.subTest(word=word):
                self.assertEqual(kw_candidates.sanitize(word), word)
                self.assertFalse(kw_candidates.is_generic(word), word)

    def test_links_are_not_learned_as_keywords(self):
        for raw in ('https://t.me/lzjjjjj', '交流频道:https://t.me/lzjjjjj', 'www.example.com'):
            with self.subTest(raw=raw):
                self.assertEqual(kw_candidates.sanitize(raw), '')


class ProfileEvidenceTests(unittest.TestCase):
    def validate(self, quote, source):
        return bool(quote) and quote in source

    def findings(self, bio, evidence):
        from review_verdict import profile_findings
        return profile_findings({'bio_is_ad': True, 'bio_evidence': evidence}, '', bio, self.validate)

    def test_channel_link_in_bio_is_not_ad_evidence(self):
        bio = '交流频道:https://t.me/lzjjjjjjjjjjj'
        found, invalid = self.findings(bio, bio)
        self.assertEqual(found, {})
        self.assertIn('bio', invalid)

    def test_contact_only_bio_is_not_ad_evidence(self):
        for bio in ('请务必通过专属机器人留言 t.me/Ruin_robot',
                    '请务必通过专属机器人留言 @Ruin_robot',
                    '本人频道 t.me/lzjjjjjjjjjjj',
                    '专属客服 @s5_support',
                    '交流频道:https://t.me/lzjjjjjjjjjjj'):
            with self.subTest(bio=bio):
                found, invalid = self.findings(bio, bio)
                self.assertEqual(found, {})
                self.assertIn('bio', invalid)

    def test_contact_only_with_solicitation_still_counts(self):
        for bio in ('加频道领福利 t.me/abc', '私聊我领福利 t.me/abc',
                    '收米一天八九千 联系 @boss'):
            with self.subTest(bio=bio):
                found, _ = self.findings(bio, bio)
                self.assertEqual(found.get('bio'), bio)

    def test_contact_only_words_are_not_learned(self):
        for word in ('请务必通过专属机器人留言', '请务必通过专属机器人留言t.me/Ruin_robot',
                     '专属客服'):
            with self.subTest(word=word):
                self.assertEqual(kw_candidates.sanitize(word), '')
                self.assertTrue(kw_candidates.contact_only(word), word)

    def test_generic_words_with_link_are_not_ad_evidence(self):
        for bio in ('交流群 https://t.me/abc', '本人频道 www.example.com'):
            with self.subTest(bio=bio):
                found, invalid = self.findings(bio, bio)
                self.assertEqual(found, {})

    def test_link_with_real_solicitation_still_counts(self):
        bio = '加我领福利 https://t.me/abc'
        found, _ = self.findings(bio, bio)
        self.assertEqual(found.get('bio'), bio)

    def test_plain_ad_phrase_still_counts(self):
        bio = '收米一天八九千'
        found, _ = self.findings(bio, bio)
        self.assertEqual(found.get('bio'), bio)


class PromoteValidationTests(unittest.TestCase):
    """后台手动晋升/保存词库时也要挡住泛化词与链接，避免“显示已入库但不生效”。"""

    def setUp(self):
        ns = load(dict(re=re, kw_candidates=kw_candidates,
                       squash=lambda s: re.sub(r'\s+', '', str(s or '')).lower()),
                  'library_word_problem')
        self.problem = ns['library_word_problem']

    def test_generic_and_link_words_are_rejected(self):
        for kind, word, reason in (
                ('ad_keyword', '频道', '泛化词'),
                ('bio', '交流频道', '泛化词'),
                ('phrase', '欢迎加入交流群', '泛化词'),
                ('name', 'https://t.me/abc', '链接词条'),
                ('phrase', '交流频道:https://t.me/x', '链接词条')):
            with self.subTest(kind=kind, word=word):
                self.assertEqual(self.problem(kind, word), reason)

    def test_length_limits_follow_each_library(self):
        self.assertEqual(self.problem('ad_keyword', 'abc'), '广告词长度需 4–30 字符')
        self.assertEqual(self.problem('phrase', '短词'), '短语长度需 6–80 字符')
        self.assertEqual(self.problem('name', 'a'), '昵称/简介词清洗后为空')

    def test_real_ad_words_still_pass(self):
        for kind, word in (('ad_keyword', '收米一天八九千'), ('phrase', '加频道领福利'),
                           ('name', '加频道领福利'), ('bio', '收米一天八九千')):
            with self.subTest(kind=kind, word=word):
                self.assertEqual(self.problem(kind, word), '')


class MatchTests(unittest.TestCase):
    def test_bio_library_ignores_generic_entries(self):
        ns = load(app_ns(bio_keywords=['频道', '交流群', '交流频道', '收米一天八九千']),
                  'match_bio_keywords')
        match_bio = ns['match_bio_keywords']
        self.assertEqual(match_bio('交流频道:https://t.me/lzjjjjj'), '')
        self.assertEqual(match_bio('本人频道 / 交流群欢迎'), '')
        self.assertEqual(match_bio('收米一天八九千'), '收米一天八九千')

    def test_name_library_ignores_generic_entries(self):
        ns = load(app_ns(name_keywords=['频道', '加频道领福利']), 'match_name_keywords')
        match_name = ns['match_name_keywords']
        self.assertEqual(match_name('某某频道'), '')
        self.assertEqual(match_name('加频道领福利'), '加频道领福利')

    def test_text_library_ignores_generic_entries(self):
        ns = load(app_ns(keywords=['频道', '交流群', '收米一天八九千']), 'local_hit')
        local_hit = ns['local_hit']
        self.assertEqual(local_hit('欢迎来到我的频道'), '')
        self.assertEqual(local_hit('这里是交流群'), '')
        self.assertIn('收米一天八九千', local_hit('收米一天八九千，稳'))


if __name__ == '__main__':
    unittest.main()
