"""纯贴纸免审开关：默认关；开启后仅放行无文字、无引用、非富文本的贴纸。"""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def load_helper(allow):
    node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'pure_sticker_pass')
    ns = {'ALLOW_PURE_STICKER': allow}
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<sticker>', 'exec'), ns)
    return ns['pure_sticker_pass']


class PureStickerPassTests(unittest.TestCase):
    def test_switch_off_never_passes(self):
        fn = load_helper(False)
        self.assertFalse(fn(NS(sticker=object()), '', '', False))

    def test_switch_on_passes_pure_sticker(self):
        fn = load_helper(True)
        self.assertTrue(fn(NS(sticker=object()), '', '', False))

    def test_switch_on_still_blocks_text_quote_and_rich(self):
        fn = load_helper(True)
        self.assertFalse(fn(NS(sticker=object()), '带字', '', False))
        self.assertFalse(fn(NS(sticker=object()), '', '引用内容', False))
        self.assertFalse(fn(NS(sticker=object()), '', '', True))
        self.assertFalse(fn(NS(sticker=None), '', '', False))
        self.assertFalse(fn(NS(), '', '', False))

    def test_handler_passes_stickers_before_text_review(self):
        node = next(n for n in TREE.body
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == 'tg_message_handler')
        src = ast.unparse(node)
        self.assertIn('pure_sticker_pass', src)
        self.assertLess(src.index('pure_sticker_pass'), src.index('evaluate_text('))
        self.assertIn('纯贴纸放行', src)
        # 跳过必须发生在文字审核的 contextvar 设置之前，避免残留 uncertain 标记。
        self.assertLess(src.index('pure_sticker_pass'), src.index('review_scope.set'))

    def test_switch_is_configurable_default_off(self):
        env_src = Path(__file__).with_name('env_config.py').read_text('utf-8')
        self.assertIn("'allow_pure_sticker': ('ALLOW_PURE_STICKER', False, bool)", env_src)
        app_src = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertIn("ALLOW_PURE_STICKER = config.get(\"allow_pure_sticker\", False)", app_src)
        self.assertIn("candidate['allow_pure_sticker']", app_src)

    def test_text_insufficiency_records_detail_codes(self):
        node = next(n for n in TREE.body
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == 'evaluate_text')
        src = ast.unparse(node)
        self.assertIn('empty_text', src)
        self.assertIn('text_too_short', src)


if __name__ == '__main__':
    unittest.main()
