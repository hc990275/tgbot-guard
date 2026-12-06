"""借引用推广检测：引用命中词库且本人只@人 → 违规；反诈/正常讨论放行。"""
import ast
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))
NODES = [n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name in
         ('_strip_mentions_and_links', 'quoted_promotion_abuse')]


def make_detector(cfg=None):
    ns = {
        're': re,
        'config': cfg or {'ad_policy': {}},
        'safe_search': lambda pat, text: bool(pat and re.search(pat, text or '', re.I)),
        'match_any_rule_library': lambda text='', name='', bio='': ('命中词库「上押」' if '上押' in (text or '') else ''),
        'check_fast_ad_patterns': lambda text: (True, '黑产推广特征') if ('佛爷' in (text or '') or '88889' in (text or '')) else (False, ''),
    }
    exec(compile(ast.Module(body=NODES, type_ignores=[]), '<q>', 'exec'), ns)
    return ns['quoted_promotion_abuse']


class QuotedPromotionTests(unittest.TestCase):
    def test_quote_ad_plus_only_mention_is_abuse(self):
        detect = make_detector()
        ctx = "引用；原作者=123 / 某人：🔥佛爷集团【只做数据】上押88889U 全球热门实时数据 欢迎采购对接"
        self.assertTrue(detect("@foye9688 @foye9688", ctx))

    def test_quote_keyword_library_hit_is_abuse(self):
        detect = make_detector()
        ctx = "被回复消息；作者=1 / 某人；message_id=5：加我上押日赚8000"
        self.assertTrue(detect("@abc", ctx))

    def test_anti_fraud_context_is_allowed(self):
        detect = make_detector({'ad_policy': {'discussion': r'别信|警惕|诈骗|防范'}})
        ctx = "引用；原作者=1 / 广告号：上押88889U 佛爷集团"
        self.assertEqual(detect("大家别信这个诈骗广告", ctx), "")
        self.assertEqual(detect("@someone", ctx + " 反诈提醒：警惕"), "")

    def test_own_substantive_text_is_allowed(self):
        detect = make_detector()
        ctx = "引用；原作者=1 / 广告号：上押88889U"
        # 自己写了超过 4 个实质字，属于正常引用讨论，不碰
        self.assertEqual(detect("这个数据是真的吗有人了解吗", ctx), "")

    def test_no_quote_is_allowed(self):
        detect = make_detector()
        self.assertEqual(detect("@foye9688", ""), "")

    def test_quote_without_ad_is_allowed(self):
        detect = make_detector()
        ctx = "引用；原作者=1 / 群友：今天天气不错啊大家早"
        self.assertEqual(detect("@abc", ctx), "")

    def test_mentions_and_links_stripped_for_own_length(self):
        detect = make_detector()
        ctx = "引用；原作者=1 / 广告号：佛爷集团上押88889U"
        # 只有@和链接，去掉后无实质文字，应判违规
        self.assertTrue(detect("@foye9688 @abc https://t.me/x", ctx))


if __name__ == '__main__':
    unittest.main()
