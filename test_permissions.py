"""权限收紧：trusted 只免审、不给管理命令权限；/check 全档案显示补充信号。"""
import ast
import unittest
from pathlib import Path

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))
SRC = Path(__file__).with_name('app.py').read_text('utf-8')


def fn(name):
    return next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)


class PermissionTests(unittest.TestCase):
    def test_is_manager_excludes_trusted(self):
        # 去掉 docstring 后，代码体不含 trusted 判断
        node = fn('is_manager')
        code_only = ast.unparse(ast.Module(body=[node], type_ignores=[])).replace(node.body[0].value.value, '')
        self.assertIn('admin_tg_id', code_only)
        self.assertIn('is_chat_admin', code_only)
        self.assertNotIn('trusted', code_only)  # 关键：trusted 不算管理

    def test_check_group_uses_is_manager(self):
        src = ast.unparse(fn('cmd_check_user'))
        self.assertIn('is_manager', src)
        self.assertNotIn('is_admin or await is_chat_admin', src)

    def test_emoji_uses_is_manager(self):
        src = ast.unparse(fn('cmd_emoji_ids'))
        self.assertIn('is_manager', src)

    def test_manager_callbacks_superadmin_only(self):
        # 权限判断行必须是 superadmin only（trusted 只出现在 mgr_untrust 的操作体里）
        for name in ('emoji_block_callback', 'mgr_risk_callback'):
            src = ast.unparse(fn(name))
            self.assertIn('admin_tg_id', src, name)
            self.assertNotIn('from_user.id in config', src, name)
            self.assertNotIn('from_user.id in', src, name)

    def test_private_query_superadmin_only(self):
        src = ast.unparse(fn('handle_private_answer'))
        # is_admin 只判断 admin_tg_id，不含 trusted
        self.assertIn("is_admin = user.id == config.get('admin_tg_id', 0)", src)

    def test_check_wrapper_adds_extra_signals_to_all_cards(self):
        src = ast.unparse(fn('query_user_risk_profile'))
        self.assertIn('extra_risk_signals', src)
        self.assertIn('requester_is_admin', src)
        self.assertIn('card +', src)
        self.assertIsNotNone(fn('_query_user_risk_profile_base'))

    def test_whitelist_exemption_still_keeps_trusted(self):
        # 免审分支仍保留 trusted（白名单本职）
        handler = ast.unparse(fn('tg_message_handler'))
        self.assertIn("user.id in config.get('trusted', [])", handler)


if __name__ == '__main__':
    unittest.main()


class BannedUserMsgTests(unittest.TestCase):
    def test_check_deletes_banned_user_replied_message(self):
        src = ast.unparse(fn('cmd_check_user'))
        self.assertIn('BANNED_USERS', src)
        self.assertIn('replied_msg.delete()', src)


class EmojiBlockActionTests(unittest.TestCase):
    def test_emoji_command_bans_when_hit_blacklist(self):
        src = ast.unparse(fn('cmd_emoji_ids'))
        self.assertIn('blacklist_user', src)
        self.assertIn('replied.delete()', src)
        self.assertIn('is_blocked', src)
        self.assertIn('已自动处置', src)
        self.assertIn('存证已发记录群', src)
