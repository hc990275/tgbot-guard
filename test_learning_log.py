"""Offline checks for auto-learning promotion gating and audit trail."""
import tempfile
import unittest
from pathlib import Path

import learning_log


class LearningLogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_first_observation_is_not_promoted_until_threshold(self):
        entry, promoted = learning_log.record(self.root, 'ad_keyword', '日赚8000')
        self.assertFalse(promoted)
        self.assertEqual(entry['hits'], 1)
        entry, promoted = learning_log.record(self.root, 'ad_keyword', '日赚8000')
        self.assertTrue(promoted)
        self.assertEqual(entry['hits'], 2)

    def test_threshold_is_configurable_and_clamped(self):
        self.assertEqual(learning_log.set_promote_after(self.root, 3), 3)
        for i in range(2):
            _, promoted = learning_log.record(self.root, 'ad_keyword', '同一个词')
            self.assertFalse(promoted)
        _, promoted = learning_log.record(self.root, 'ad_keyword', '同一个词')
        self.assertTrue(promoted)
        self.assertEqual(learning_log.set_promote_after(self.root, 99), 10)
        self.assertEqual(learning_log.set_promote_after(self.root, 0), 1)

    def test_in_library_entries_are_marked_promoted_immediately(self):
        entry, promoted = learning_log.record(self.root, 'name', '代发', source='昵称原文', in_library=True)
        self.assertTrue(promoted)
        self.assertTrue(entry['promoted'])
        self.assertEqual(entry['library'], '昵称词库')

    def test_normalized_dedupe_and_hit_accumulation(self):
        learning_log.record(self.root, 'ad_keyword', '加 我 看 教程')
        entry, promoted = learning_log.record(self.root, 'ad_keyword', '加我看教程')
        self.assertTrue(promoted)
        self.assertEqual(entry['hits'], 2)

    def test_remove_deletes_entry(self):
        learning_log.record(self.root, 'bio', '批量代发', in_library=True)
        self.assertEqual(len(learning_log.get_state(self.root)['entries']), 1)
        self.assertEqual(learning_log.remove(self.root, 'bio', '批量代发'), 1)
        self.assertEqual(len(learning_log.get_state(self.root)['entries']), 0)

    def test_mark_promoted_and_state_roundtrip(self):
        learning_log.record(self.root, 'ad_keyword', '六合彩')
        self.assertFalse(learning_log.get_state(self.root)['entries'][0]['promoted'])
        self.assertTrue(learning_log.mark_promoted(self.root, 'ad_keyword', '六合彩'))
        self.assertTrue(learning_log.get_state(self.root)['entries'][0]['promoted'])

    def test_corrupt_file_falls_back_safely(self):
        (self.root / 'learning_log.json').write_text('not json')
        state = learning_log.get_state(self.root)
        self.assertEqual(state['entries'], [])
        self.assertGreaterEqual(state['promote_after'], 1)


if __name__ == '__main__':
    unittest.main()
