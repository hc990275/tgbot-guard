"""消息自动清理：/check 卡、加黑加白回执、管理命令秒删。"""
import ast
import unittest
from pathlib import Path

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))
SRC = Path(__file__).with_name('app.py').read_text('utf-8')


def fn(name):
    return next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)


class MsgCleanupTests(unittest.TestCase):
    def test_admin_cmd_reply_helper_deletes_command_and_reply(self):
        src = ast.unparse(fn('admin_cmd_reply'))
        self.assertIn('msg.delete()', src)
        self.assertIn('delete_later(sent', src)

    def test_reply_sent_before_command_deleted(self):
        # 回归：先删命令再 reply_text 会触发 "Message to be replied not found"
        src = ast.unparse(fn('admin_cmd_reply'))
        send_pos = src.find('chat.send_message')
        if send_pos < 0:
            send_pos = src.find('msg.reply_text')
        del_pos = src.find('msg.delete()')
        self.assertGreater(send_pos, 0)
        self.assertGreater(del_pos, 0)
        self.assertLess(send_pos, del_pos, '必须先发回执再删命令消息')

    def test_check_card_auto_deletes(self):
        src = ast.unparse(fn('cmd_check_user'))
        self.assertIn('admin_cmd_reply', src)
        self.assertNotIn('await msg.reply_text(card', src)

    def test_add_ban_whitelist_receipt_auto_deletes(self):
        handler = ast.unparse(fn('tg_message_handler'))
        # 加黑加白回执改用 admin_cmd_reply
        self.assertGreaterEqual(handler.count('admin_cmd_reply('), 2)
        self.assertIn('已移白并记录黑名单', handler)
        self.assertIn('已加白并清两处黑名单', handler)
        self.assertIn('reply_action_receipt', handler)

    def test_extra_risk_signals_includes_three_sources(self):
        src = ast.unparse(fn('extra_risk_signals'))
        self.assertIn('emoji_status.is_blocked', src)
        self.assertIn('fast_track.is_member', src)
        self.assertIn('match_name_keywords', src)
        self.assertIn('match_bio_keywords', src)
        self.assertIn('extra_risk_signals', ast.unparse(fn('query_user_risk_profile')))

    def test_all_group_notice_cards_have_delete_later(self):
        # 5 类群警示卡的 send_message 后都跟 delete_later
        for name in ('send_direct_ban_notice', 'send_temporary_mute_notice'):
            src = ast.unparse(fn(name))
            self.assertIn('delete_later', src)
        # tg_message_handler 内三处 chat.send_message 警示卡
        handler = ast.unparse(fn('tg_message_handler'))
        self.assertGreaterEqual(handler.count('delete_later(warn, NOTICE_TTL)'), 3)


if __name__ == '__main__':
    unittest.main()
