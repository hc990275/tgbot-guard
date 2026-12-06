"""违规表情状态 ID 黑名单测试。"""
import tempfile
import unittest
from pathlib import Path

import emoji_status


class EmojiStatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_default_blocked_id_present(self):
        data = emoji_status.load(self.root)
        ids = [i['id'] for i in data['blocked']]
        self.assertIn('5109774088709079680', ids)  # 看我简介引流表情

    def test_is_blocked(self):
        data = emoji_status.load(self.root)
        note = emoji_status.is_blocked(data, '5109774088709079680')
        self.assertTrue(note)
        self.assertIsNone(emoji_status.is_blocked(data, '123'))
        self.assertIsNone(emoji_status.is_blocked(data, ''))

    def test_add_dedupe_and_remove(self):
        self.assertTrue(emoji_status.add(self.root, '999', '测试'))
        self.assertFalse(emoji_status.add(self.root, '999', '重复'))
        self.assertTrue(emoji_status.is_blocked(emoji_status.load(self.root), '999'))
        self.assertTrue(emoji_status.remove(self.root, '999'))
        self.assertFalse(emoji_status.is_blocked(emoji_status.load(self.root), '999'))
        self.assertFalse(emoji_status.remove(self.root, '999'))

    def test_corrupt_file_falls_back_to_default(self):
        (self.root / 'emoji_status.json').write_text('bad json', encoding='utf-8')
        self.assertIn('5109774088709079680',
                      [i['id'] for i in emoji_status.load(self.root)['blocked']])


if __name__ == '__main__':
    unittest.main()
