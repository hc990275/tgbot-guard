"""借引用推广 AI 复核：正文只有@、引用大段广告文案时补判。"""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def load_review(ai_result):
    node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'review_quoted_promotion')
    strip = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == '_strip_fillers')
    strip_mentions = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == '_strip_mentions_and_links')
    filler = next(n for n in TREE.body if isinstance(n, ast.Assign) and
                  any(isinstance(t, ast.Name) and t.id == '_FILLER_WORDS' for t in n.targets))
    import re
    ns = {
        'TEXT_PROMPT': 'prompt',
        'config': {'ad_policy': {}},
        'safe_search': lambda pat, text: bool(pat and re.search(pat, text or '', re.I)),
        'squash': lambda s: ''.join(str(s).split()),
        'evaluate_text': AsyncMock(return_value=ai_result),
        'logger': NS(debug=lambda *a: None),
        're': re,
    }
    exec(compile(ast.Module(body=[filler, strip, strip_mentions, node], type_ignores=[]), '<q>', 'exec'), ns)
    return ns['review_quoted_promotion'], ns['evaluate_text']


class QuotedAITests(unittest.IsolatedAsyncioTestCase):
    CTX = "引用；原作者=1 / 某人：📢行业营销数据服务 广告截留 信息流表单 精准客户线索 t加1出 内鬼料子 海外数据 全球各种料子"

    async def test_long_quote_with_at_only_triggers_ai(self):
        review, ai = load_review((True, 'AI判定：明确引流广告', None))
        r = await review('@chengniu666 @chengniu666', self.CTX)
        self.assertTrue(r)
        self.assertIn('借引用推广', r)
        ai.assert_awaited()

    async def test_own_substantive_text_skips(self):
        review, ai = load_review((True, 'x', None))
        r = await review('这个报价表在哪里可以找到呢', self.CTX)
        self.assertEqual(r, '')
        ai.assert_not_awaited()

    async def test_short_quote_skips(self):
        review, ai = load_review((True, 'x', None))
        r = await review('@abc', '引用；原作者=1：今天天气不错')
        self.assertEqual(r, '')

    async def test_anti_fraud_skips(self):
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'review_quoted_promotion')
        import re
        ns = {
            'TEXT_PROMPT': 'prompt',
            'config': {'ad_policy': {'discussion': r'别信|反诈|警惕'}},
            'safe_search': lambda pat, text: bool(pat and re.search(pat, text or '', re.I)),
            'squash': lambda s: ''.join(str(s).split()),
            'evaluate_text': AsyncMock(return_value=(True, 'x', None)),
            'logger': NS(debug=lambda *a: None),
            're': re,
            '_strip_fillers': lambda s: re.sub(r'的|了|啊', '', s),
            '_strip_mentions_and_links': lambda s: re.sub(r'[\s\W_]+', '', re.sub(r'@[A-Za-z0-9_]+|https?://\S+|t\.me/\S+', '', s or '')),
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<q>', 'exec'), ns)
        r = await ns['review_quoted_promotion']('@abc', self.CTX + ' 反诈提醒：大家别信')
        self.assertEqual(r, '')


if __name__ == '__main__':
    unittest.main()
