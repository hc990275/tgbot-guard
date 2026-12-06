"""群内 /emoji 命令：提取消息与用户的表情 ID 并加入黑名单。"""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


class EmojiCmdTests(unittest.TestCase):
    def test_extract_custom_emoji_ids_from_entities(self):
        node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'extract_custom_emoji_ids')
        ns = {'MessageEntity': NS(CUSTOM_EMOJI='custom_emoji')}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<e>', 'exec'), ns)
        # 模拟两条消息实体
        e1 = NS(type='custom_emoji', custom_emoji_id='12345')
        e2 = NS(type='text_link', url='http://x')
        e3 = NS(type='custom_emoji', custom_emoji_id='12345')  # 重复
        e4 = NS(type='custom_emoji', custom_emoji_id='67890')
        msg = NS(text='hi', entities=[e1, e2, e3], caption='cap', caption_entities=[e4])
        self.assertEqual(ns['extract_custom_emoji_ids'](msg), ['12345', '67890'])

    def test_cmd_registered_and_callback(self):
        src = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertIn('CommandHandler("emoji", cmd_emoji_ids)', src)
        self.assertIn('CallbackQueryHandler(emoji_block_callback', src)
        self.assertIn('emablk_add:', src)

    def test_no_exposable_nickname_emoji_claim(self):
        # 明确告知用户昵称表情拿不到 ID
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'cmd_emoji_ids')
        src = ast.unparse(fn)
        self.assertIn('昵称里的表情', src)
        self.assertIn('Bot API', src)


if __name__ == '__main__':
    unittest.main()
