import ast
import unittest
from pathlib import Path

TREE = ast.parse(Path(__file__).with_name('app.py').read_text())

class FastRuleTests(unittest.TestCase):
    def test_promo_validation_and_disabled_default(self):
        names = {'parse_promo_links', 'promo_button_rows'}
        ns = {'config': {}, 'InlineKeyboardButton': lambda label, **kw: (label, kw)}
        nodes = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in names]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<promo>', 'exec'), ns)
        self.assertEqual(ns['promo_button_rows'](), [])
        for value in ('解封|javascript:alert(1)', '链接|https://user:pass@example.com', '无分隔符'):
            with self.assertRaises(ValueError):
                ns['parse_promo_links'](value)
        links = ns['parse_promo_links']('官方群|https://t.me/example\n频道|https://t.me/channel')
        ns['config'].update(promo_links_enabled=True, promo_links=links)
        self.assertEqual(len(ns['promo_button_rows']()), 2)
        # 后台填什么名称就显示什么名称，不再强加固定前缀。
        self.assertEqual(ns['promo_button_rows']()[0][0][0], '官方群')
        self.assertEqual(ns['promo_button_rows']()[1][0][0], '频道')

    def test_custom_button_labels_and_limits(self):
        names = {'parse_promo_links', 'promo_button_rows'}
        ns = {'config': {}, 'InlineKeyboardButton': lambda label, **kw: (label, kw)}
        nodes = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in names]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<promo>', 'exec'), ns)
        with self.assertRaises(ValueError):
            ns['parse_promo_links']('|https://t.me/nolabel')
        with self.assertRaises(ValueError):
            ns['parse_promo_links']('名|http://t.me/insecure')
        with self.assertRaises(ValueError):
            ns['parse_promo_links']('名' * 41 + '|https://t.me/x')
        with self.assertRaises(ValueError):
            ns['parse_promo_links']('\n'.join(f'名称{i}|https://t.me/g{i}' for i in range(9)))
        ns['config'].update(promo_links_enabled=False,
                            promo_links=[{'label': '官方频道', 'url': 'https://t.me/ch'}])
        self.assertEqual(ns['promo_button_rows'](), [])

    def test_candidate_pool_flow_is_removed(self):
        self.assertNotIn('KW_CANDIDATE_POOL', Path(__file__).with_name('app.py').read_text())
        source = Path(__file__).with_name('app.py').read_text()
        self.assertNotIn('/api/kw_candidates', source)
        self.assertNotIn('loadKwCandidates', source)
        self.assertNotIn('AI 自动沉淀候选词池', source)

    def test_fast_track_bypass_precedes_rule_and_ai_checks(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'tg_message_handler')
        source = ast.unparse(fn)
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call)]
        bypass = min(n.lineno for n in calls if isinstance(n.func, ast.Attribute) and n.func.attr == 'is_member')
        match = min(n.lineno for n in calls if isinstance(n.func, ast.Name) and n.func.id == 'match_any_rule_library')
        ai = min(n.lineno for n in calls if isinstance(n.func, ast.Name) and n.func.id == 'evaluate_text')
        self.assertLess(bypass, match)
        self.assertLess(bypass, ai)
        self.assertIn('fast_track.is_member', source)

    def test_god_join_keeps_self_service_and_direct_notice_is_background(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_inspect_new_member')
        god_branch = next(n for n in ast.walk(fn) if isinstance(n, ast.If) and isinstance(n.test, ast.Name) and n.test.id == 'hit_god')
        call = next(n for n in ast.walk(god_branch) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == '_punish')
        self.assertFalse(any(k.arg == 'direct_ban' and getattr(k.value, 'value', False) for k in call.keywords))
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_punish')
        source = ast.unparse(fn)
        # 顺序：本群封禁 → 本群存证与通知 → 其他受控群封禁 → 回填最终结果
        self.assertLess(source.index('await send_direct_ban_notice'),
                        source.index('ban_user_everywhere'))
        self.assertLess(source.index('ban_user_everywhere'),
                        source.index('await update_ban_result'))


class JoinLatencyTests(unittest.TestCase):
    def test_god_lookup_only_after_bio_library_misses(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_inspect_new_member')
        src = ast.unparse(fn)
        # 杀神查询必须在简介词库判定之后；命中简介直接 return，不发起在线查询。
        self.assertLess(src.index('match_bio_keywords'), src.index('check_god_banned_full'))

    def test_bio_library_checked_before_god_verdict(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_inspect_new_member')
        src = ast.unparse(fn)
        bio = src.index('match_bio_keywords')
        god_verdict = src.index('if hit_god')
        self.assertLess(bio, god_verdict, '简介词库命中应优先于杀神判定，避免白等在线查询')
