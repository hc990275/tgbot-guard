"""Offline checks for the independent review-exempt fast-track whitelist."""
import json
import tempfile
import unittest
from pathlib import Path

import fast_track


class FastTrackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_add_with_default_note_and_dedupe(self):
        self.assertTrue(fast_track.add(self.root, 12345))
        self.assertFalse(fast_track.add(self.root, 12345))  # 重复不覆盖
        entries = fast_track.load(self.root)
        self.assertEqual(entries['12345'], '发言五条以上')
        self.assertTrue(fast_track.is_member(entries, 12345))
        self.assertFalse(fast_track.is_member(entries, 999))

    def test_custom_note(self):
        fast_track.add(self.root, 777, '手动添加：老群友')
        self.assertEqual(fast_track.load(self.root)['777'], '手动添加：老群友')

    def test_remove(self):
        fast_track.add(self.root, 123)
        self.assertTrue(fast_track.remove(self.root, 123))
        self.assertFalse(fast_track.is_member(fast_track.load(self.root), 123))
        self.assertFalse(fast_track.remove(self.root, 123))

    def test_legacy_list_format_migrates(self):
        (self.root / 'fast_track.json').write_text(json.dumps([111, 222]), encoding='utf-8')
        entries = fast_track.load(self.root)
        self.assertEqual(entries['111'], '发言五条以上')
        self.assertEqual(entries['222'], '发言五条以上')

    def test_corrupt_file_falls_back_empty(self):
        (self.root / 'fast_track.json').write_text('bad json', encoding='utf-8')
        self.assertEqual(fast_track.load(self.root), {})


if __name__ == '__main__':
    unittest.main()
