"""Settings round trips use temporary projects, never production configuration."""
import ast
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from ad_rules import DEFAULT_RULES, parse_rule_lines, validate_rules, safe_search, POLICY_FIELDS, validate_policy
from env_config import EnvSettings, FIELDS, DEFAULT_KEYWORDS, DEFAULT_WHITELIST

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


class SettingsPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.settings = EnvSettings(self.root)
        self.config = self.settings.load()
        self.ns = dict(config=self.config, DEFAULT_RULES=DEFAULT_RULES,
                       DEFAULT_KEYWORDS=DEFAULT_KEYWORDS, DEFAULT_WHITELIST=DEFAULT_WHITELIST,
                       validate_rules=validate_rules, parse_rule_lines=parse_rule_lines,
                       POLICY_FIELDS=POLICY_FIELDS, validate_policy=validate_policy,
                       save_config=self.settings.save, logger=Mock())
        fn = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'apply_form')
        exec(compile(ast.Module(body=[fn], type_ignores=[]), '<form>', 'exec'), self.ns)

    def apply(self, data):
        self.ns['apply_form'](data)
        self.ns['config'] = EnvSettings(self.root).load()
        return self.ns['config']

    def test_retired_chat_setting_in_old_install_is_ignored(self):
        (self.root / '.env').write_text('AI_CHAT_DELETE="true"\nNOTICE_TTL="45"\n')
        self.config = self.ns['config'] = self.settings.load()
        self.assertNotIn('ai_chat_delete', self.config)
        self.assertNotIn('ai_chat_delete', FIELDS)
        cfg = self.apply({'ai_chat_delete': 'true', 'notice_ttl': '60'})
        self.assertNotIn('ai_chat_delete', cfg)
        self.assertEqual(cfg['notice_ttl'], 60)

    def test_ordinary_words_can_be_added_removed_and_cleared_without_default_resurrection(self):
        cfg = self.apply({'keywords': '新增短语\n代刷\n新增短语'})
        self.assertEqual(cfg['keywords'], ['新增短语', '代刷'])
        self.assertEqual(self.apply({'keywords': '代刷'})['keywords'], ['代刷'])
        self.assertEqual(self.apply({'keywords': ''})['keywords'], [])
        self.assertEqual(EnvSettings(self.root).load()['keywords'], [])

    def test_generic_and_link_words_are_not_added_but_existing_entries_survive(self):
        cfg = self.apply({'keywords': '频道\n收米一天八九千\nhttps://t.me/promo'})
        self.assertEqual(cfg['keywords'], ['收米一天八九千'])
        self.ns['config']['keywords'] = ['https://t.me/keep']
        cfg = self.apply({'keywords': 'https://t.me/keep\n频道'})
        self.assertEqual(cfg['keywords'], ['https://t.me/keep'])

    def test_existing_json_is_authoritative_over_stale_env_words(self):
        self.settings.save(self.config)
        (self.root/'ad_keywords.json').write_text('[]')
        self.assertEqual(EnvSettings(self.root).load()['keywords'], [])

    def test_regex_edit_delete_and_button_words_survive_restart(self):
        cfg = self.apply({'ad_rules_text': r'测试匹配|接码\d+', 'ad_rules_compact': '',
                          'ad_rules_buttons': '购买\n点我\n购买'})
        self.assertEqual(cfg['ad_rules']['text'], [[r'接码\d+', '测试匹配']])
        self.assertEqual(cfg['ad_rules']['compact'], [])
        self.assertEqual(cfg['ad_rules']['buttons'], ['购买', '点我'])
        cfg = self.apply({'ad_rules_text': '', 'ad_rules_compact': '', 'ad_rules_buttons': ''})
        self.assertEqual(cfg['ad_rules'], {'text': [], 'compact': [], 'buttons': []})

    def test_bad_regex_rejects_form_before_any_write(self):
        self.settings.save(self.config)
        baseline = {p.name:p.read_bytes() for p in self.root.iterdir() if p.is_file()}
        with self.assertRaises(ValueError):
            self.apply({'notice_ttl': '60', 'ad_rules_text': '非法|('})
        self.assertEqual(baseline, {p.name:p.read_bytes() for p in self.root.iterdir() if p.is_file()})

    def test_legacy_defaults_counts_and_timeout(self):
        self.assertEqual({k:len(v) for k,v in DEFAULT_RULES.items()}, {'text':0,'compact':0,'buttons':0})
        self.assertEqual(DEFAULT_KEYWORDS, [])
        self.assertEqual(DEFAULT_WHITELIST, [])
        self.assertFalse(self.config['ad_policy']['bot_checks'])
        self.assertTrue(all(self.config['ad_policy'][key] == '' for key in POLICY_FIELDS))
        self.assertTrue(safe_search(r'日赚\d+', '日赚8000'))
        self.assertFalse(safe_search(r'(a+)+$', 'a'*11000+'!'))

    def test_runtime_risk_function_uses_only_editable_rules(self):
        names = {'check_fast_ad_patterns'}
        nodes = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in names]
        cfg = {'ad_rules': {'text': [[r'独家测试', '自定义']], 'compact': [], 'buttons': ['自定义按钮']}}
        ns = dict(config=cfg, DEFAULT_RULES=DEFAULT_RULES, re=re, safe_search=safe_search,
                  squash=lambda v: ''.join(v.split()).lower(),
                  check_pure_mention_spam=lambda *a: (False,''), detect_bot_matrix_spam=lambda *a: (False,''))
        exec(compile(ast.Module(body=nodes,type_ignores=[]), '<risk>', 'exec'),ns)
        self.assertTrue(ns['check_fast_ad_patterns']('独家测试')[0])
        self.assertTrue(ns['check_fast_ad_patterns']('', ['自定义按钮'])[0])
        cfg['ad_rules']={'text':[],'compact':[],'buttons':[]}
        self.assertEqual(ns['check_fast_ad_patterns']('日赚8000接码代刷', ['自定义按钮']), (False,''))
