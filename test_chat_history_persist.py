"""Offline checks: chat history survives save/load and join order is 1,2,4,3,5,6."""
import ast
import json
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def load_helpers(root, atomic_write):
    nodes = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in ('load_user_group_stats', 'save_user_group_stats')]
    ns = {
        'USER_GROUP_STATS_FILE': root / 'user_group_stats.json',
        'USER_CHAT_HISTORY': {},
        'USER_GROUP_STATS': {},
        'json': json,
        'deque': deque,
        'clean_surrogates': lambda v: v,
        'atomic_write': atomic_write,
        'logger': NS(warning=Mock(), error=Mock()),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<helpers>', 'exec'), ns)
    return ns


class ChatHistoryPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.write = lambda p, s: p.write_text(s, encoding='utf-8')

    def _roundtrip(self, ns):
        ns['save_user_group_stats']()
        fresh = load_helpers(self.root, self.write)
        fresh['load_user_group_stats']()
        return fresh

    def test_history_survives_save_and_load(self):
        ns = load_helpers(self.root, self.write)
        ns['USER_GROUP_STATS']['-100_1'] = {'total_msgs': 3}
        ns['USER_CHAT_HISTORY']['-100_1'] = deque([
            {'text': '第一条', 'time': '10:00:00', 'ts': 100.0},
            {'text': '第二条', 'time': '10:00:05', 'ts': 105.0},
        ], maxlen=10)
        restored = self._roundtrip(ns)
        self.assertEqual(restored['USER_GROUP_STATS']['-100_1']['total_msgs'], 3)
        hist = restored['USER_CHAT_HISTORY']['-100_1']
        self.assertIsInstance(hist, deque)
        self.assertEqual([h['text'] for h in hist], ['第一条', '第二条'])
        self.assertEqual(hist.maxlen, 10)

    def test_history_capped_at_ten_after_reload(self):
        ns = load_helpers(self.root, self.write)
        ns['USER_CHAT_HISTORY']['k'] = deque([{'text': str(i), 'time': 't', 'ts': i} for i in range(15)], maxlen=10)
        restored = self._roundtrip(ns)
        self.assertEqual(len(restored['USER_CHAT_HISTORY']['k']), 10)

    def test_old_format_without_history_still_loads(self):
        (self.root / 'user_group_stats.json').write_text(json.dumps({'-100_2': {'total_msgs': 7}}), encoding='utf-8')
        ns = load_helpers(self.root, self.write)
        ns['load_user_group_stats']()
        self.assertEqual(ns['USER_GROUP_STATS']['-100_2']['total_msgs'], 7)
        self.assertEqual(ns['USER_CHAT_HISTORY'], {})

    def test_corrupt_file_falls_back_to_empty(self):
        (self.root / 'user_group_stats.json').write_text('not json', encoding='utf-8')
        ns = load_helpers(self.root, self.write)
        ns['load_user_group_stats']()
        self.assertEqual(ns['USER_GROUP_STATS'], {})
        self.assertEqual(ns['USER_CHAT_HISTORY'], {})


class JoinOrderTests(unittest.TestCase):
    def test_bio_library_before_god_lookup(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_inspect_new_member')
        src = ast.unparse(fn)
        bio = src.index('match_bio_keywords')
        god = src.index('check_god_banned_full')
        ai = src.index('review_profile')
        self.assertLess(bio, god, '简介词库(4)必须排在杀神查询(3)之前')
        self.assertLess(god, ai, '杀神(5)必须排在 AI(6)之前')

    def test_god_lookup_not_called_in_bio_hit_branch(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == '_inspect_new_member')
        hits = [n for n in ast.walk(fn) if isinstance(n, ast.If) and 'hit_bio_kw' in ast.unparse(n.test)]
        self.assertTrue(hits)
        block = ast.unparse(hits[0])
        self.assertNotIn('check_god_banned_full', block)


if __name__ == '__main__':
    unittest.main()
