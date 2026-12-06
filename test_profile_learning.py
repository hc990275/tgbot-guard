"""Offline checks: profile learning never contacts Telegram or the AI provider."""
import ast
import json
import logging
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import kw_candidates
import learning_log

SOURCE = Path(__file__).with_name('app.py').read_text('utf-8')
TREE = ast.parse(SOURCE)


class ProfileLearningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {'name_keywords': ['已有词'], 'bio_keywords': []}
        fn = next(n for n in TREE.body if isinstance(n, ast.FunctionDef)
                  and n.name == 'auto_learn_profile_keyword')
        self.ns = dict(config=self.config, ROOT=self.root, json=json,
                       re=re,
                       kw_candidates=kw_candidates, learning_log=learning_log,
                       squash=lambda s: ''.join(s.split()).lower(),
                       logger=logging.getLogger('test'),
                       atomic_write=lambda p, s: p.write_text(s, encoding='utf-8'))
        evidence = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'valid_ad_evidence')
        exec(compile(ast.Module(body=[fn, evidence], type_ignores=[]), '<learning>', 'exec'), self.ns)
        self.learn = self.ns['auto_learn_profile_keyword']

    def test_writes_correct_formal_library_and_deduplicates(self):
        self.assertTrue(self.learn('name', '抵押车专卖', '抵押车专卖🔥 Patel'))
        self.assertEqual(json.loads((self.root / 'name_keywords.json').read_text()),
                         ['已有词', '抵押车专卖'])
        self.assertFalse(self.learn('name', '抵押车专卖', '抵押车专卖🔥 Patel'))
        self.assertTrue(self.learn('bio', '批量代发', '提供批量代发服务'))
        self.assertEqual(self.config['bio_keywords'], ['批量代发'])

    def test_rejects_hallucinations_cross_field_and_invalid_values(self):
        for kind, word, source in [('name', '批量代发', '普通昵称'),
                                   ('bio', None, '简介'), ('other', '代发', '代发')]:
            self.assertFalse(self.learn(kind, word, source))
        self.assertEqual(list(self.root.iterdir()), [])

    def test_failed_write_does_not_mutate_active_library(self):
        self.ns['atomic_write'] = Mock(side_effect=OSError('disk unavailable'))
        self.assertFalse(self.learn('name', '抵押车专卖', '抵押车专卖🔥 Patel'))
        self.assertEqual(self.config['name_keywords'], ['已有词'])

    def test_profile_is_checked_before_learning(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                  and n.name == '_inspect_new_member')
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Name)]
        hit = next(n.lineno for n in calls if n.func.id == 'match_any_rule_library')
        review = next(n.lineno for n in calls if n.func.id == 'review_profile')
        self.assertLess(hit, review)


if __name__ == '__main__':
    unittest.main()
