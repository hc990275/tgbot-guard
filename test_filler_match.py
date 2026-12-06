"""词库容错：广告号插“的/啊”等虚词也应命中。"""
import ast
import re
import unittest
from pathlib import Path

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def make_local_hit(keywords, phrases=None):
    nodes = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in ('local_hit', '_strip_fillers')]
    # 需要 FILLER 正则常量
    filler = next(n for n in TREE.body if isinstance(n, ast.Assign) and
                  any(isinstance(t, ast.Name) and t.id == '_FILLER_WORDS' for t in n.targets))
    ns = {
        'config': {'keywords': keywords, 'phrases': phrases or []},
        'squash': lambda s: re.sub(r'\s+', '', s or ''),
        're': re,
    }
    exec(compile(ast.Module(body=[filler] + nodes, type_ignores=[]), '<l>', 'exec'), ns)
    return ns['local_hit']


class FillerMatchTests(unittest.TestCase):
    def test_exact_hit(self):
        hit = make_local_hit(['拍违停兼职'])
        self.assertTrue(hit('拍违停兼职'))

    def test_filler_insertion_hit(self):
        hit = make_local_hit(['拍违停兼职'])
        self.assertTrue(hit('拍违停的兼职'))   # 插“的”
        self.assertTrue(hit('拍违停啊兼职哦'))  # 多虚词

    def test_real_case(self):
        hit = make_local_hit(['拍违停兼职'])
        self.assertTrue(hit('兄弟们，拍违停的兼职来不？').startswith('命中关键词'))

    def test_normal_chat_not_hit(self):
        hit = make_local_hit(['拍违停兼职'])
        self.assertFalse(hit('我的兼职是做设计'))
        self.assertFalse(hit('拍违停的照片发哪里'))

    def test_short_keywords_not_loose_matched(self):
        # 2字词不做容错，避免误伤：“代的发”去虚词后是“代发”，但短词不允许容错匹配
        hit = make_local_hit(['代发'])
        self.assertFalse(hit('代的发'))  # 去虚词后是“代发”，但短词不做容错，不命中



if __name__ == '__main__':
    unittest.main()
