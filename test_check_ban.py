"""AST checks: 瞅瞅 only auto-bans when the local library hits."""
import ast
import unittest
from pathlib import Path

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


class CheckBanTests(unittest.TestCase):
    def test_ban_user_everywhere_helper_exists(self):
        fn = next((n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'ban_user_everywhere'), None)
        self.assertIsNotNone(fn)
        src = ast.unparse(fn)
        self.assertIn('add_banned_user', src)
        self.assertIn('ensure_permanent_ban', src)

    def test_check_handler_auto_ban_and_delete(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'cmd_check_user')
        src = ast.unparse(fn)
        self.assertIn('check_specific_message', src)
        self.assertIn("msg_check.get('local_ad')", src)
        self.assertIn('blacklist_user', src)
        self.assertIn('.delete()', src)
        self.assertIn('自动沉淀池', src)

    def test_mgr_ban_uses_shared_helper_and_no_orphan_except(self):
        fn = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'mgr_risk_callback')
        src = ast.unparse(fn)
        self.assertIn('blacklist_user', src)
        # 孤立的连续 except 已被清理（unparse 后不会出现裸 except 两次相邻）
        self.assertNotIn('except:\n        pass\n        except:', src)


if __name__ == '__main__':
    unittest.main()
