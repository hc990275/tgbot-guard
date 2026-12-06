"""所有卡片的用户身份显示一致性：真实昵称优先、占位假名不展示、白名单优先于杀神命中。"""
import ast
import unittest
from pathlib import Path

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def func(name):
    return next(n for n in TREE.body
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


class DisplayIdentityTests(unittest.TestCase):
    def setUp(self):
        ns = {'USER_INFO_CACHE': {}, 're': __import__('re')}
        body = [func('_is_placeholder_name'), func('_display_identity')]
        exec(compile(ast.Module(body=body, type_ignores=[]), '<helpers>', 'exec'), ns)
        self.ns = ns

    def test_placeholder_names_recognized(self):
        f = self.ns['_is_placeholder_name']
        self.assertTrue(f('用户_9162783095'))
        self.assertTrue(f('用户(9162783095)'))
        self.assertTrue(f(''))
        self.assertFalse(f('long zhou'))
        self.assertFalse(f('zcldg'))

    def test_real_name_beats_placeholder(self):
        self.ns['USER_INFO_CACHE'][123] = {'username': 'zcldg', 'full_name': 'long zhou'}
        name, handle = self.ns['_display_identity'](123, 'zcldg', '用户_123')
        self.assertEqual(name, 'long zhou')
        self.assertEqual(handle, '@zcldg')

    def test_placeholder_only_falls_back_to_username(self):
        name, handle = self.ns['_display_identity'](999, 'alice', '用户_999')
        self.assertEqual(name, '@alice')
        self.assertEqual(handle, '@alice')

    def test_no_info_falls_back_to_id(self):
        name, handle = self.ns['_display_identity'](888, '', '')
        self.assertEqual(name, '888')
        self.assertEqual(handle, '无用户名')


class UserProfileLinkTests(unittest.TestCase):
    """人工干预卡片：昵称必须是可点击超链接；有用户名走 t.me，没有走 tg://openmessage。"""

    def setUp(self):
        import html
        import re
        ns = {'USER_INFO_CACHE': {}, 're': re, '_html': html}
        body = [func('_is_placeholder_name'), func('user_profile_link')]
        exec(compile(ast.Module(body=body, type_ignores=[]), '<profile-link>', 'exec'), ns)
        self.ns = ns
        self.f = ns['user_profile_link']

    def test_username_links_the_nickname_to_public_profile(self):
        self.assertEqual(self.f(53967380, 'emospg', 'Salina Whe'),
                         "<a href='https://t.me/emospg'>Salina Whe</a>")

    def test_username_accepts_handle_with_at_sign(self):
        self.assertEqual(self.f(42, '@emospg', '昵称'),
                         "<a href='https://t.me/emospg'>昵称</a>")

    def test_missing_username_falls_back_to_private_chat_link(self):
        self.assertEqual(self.f(53967380, '', '没有用户名的人'),
                         "<a href='tg://openmessage?chat_id=53967380'>没有用户名的人</a>")

    def test_placeholder_username_is_not_used_as_url(self):
        self.assertEqual(self.f(53967380, '无用户名', '昵称'),
                         "<a href='tg://openmessage?chat_id=53967380'>昵称</a>")

    def test_username_from_cache_is_used(self):
        self.ns['USER_INFO_CACHE'][7] = {'username': 'cached_name'}
        self.assertEqual(self.f(7, '', '昵称'),
                         "<a href='https://t.me/cached_name'>昵称</a>")

    def test_label_falls_back_to_handle_then_id(self):
        self.assertEqual(self.f(7, 'someone', ''), "<a href='https://t.me/someone'>@someone</a>")
        self.assertEqual(self.f(7, '', ''), "<a href='tg://openmessage?chat_id=7'>7</a>")


class QueryIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import asyncio
        import html
        import re
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, Mock
        self.NS, self.AsyncMock = NS, AsyncMock
        self.ns = dict(asyncio=asyncio, re=re, _html=html, USER_INFO_CACHE={},
                       BANNED_USERS={}, GOD_BANNED_USERS={}, USER_GROUP_STATS={}, pending={},
                       logger=Mock(), config={'trusted': []}, CHAT_USERNAMES={},
                       InlineKeyboardMarkup=type('Keyboard', (), {'__init__': lambda self, rows: setattr(self, 'rows', rows)}),
                       InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                       check_god_banned_full=AsyncMock(return_value=(True, '联防命中')))
        nodes = [func('_is_placeholder_name'), func('_display_identity'),
                 func('resolve_query_identity'), func('user_profile_link'),
                 func('_query_user_risk_profile_base')]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<query-identity>', 'exec'), self.ns)
        self.bot = NS(get_chat=AsyncMock(side_effect=RuntimeError('unavailable')),
                      get_chat_member=AsyncMock(side_effect=RuntimeError('unavailable')))

    async def test_group_member_resolves_name_when_private_chat_is_unavailable(self):
        user = self.NS(id=42, username='fixture_handle', full_name='Fixture Name')
        self.bot.get_chat_member.return_value = self.NS(user=user)
        self.bot.get_chat_member.side_effect = None
        card, _ = await self.ns['_query_user_risk_profile_base'](
            42, self.bot, True, chat_id=-1001)
        self.assertIn('杀神名单记录', card)
        self.assertIn('<blockquote>', card)
        self.assertIn('Fixture Name', card)
        self.assertIn('@fixture_handle', card)
        self.assertNotIn('无用户名', card)
        self.bot.get_chat_member.assert_awaited_once_with(-1001, 42)

    async def test_unavailable_identity_is_unknown_not_absent(self):
        name, handle = await self.ns['resolve_query_identity'](42, self.bot, chat_id=-1001)
        self.assertEqual((name, handle), ('42', '用户名未获取'))

    async def test_verified_absent_username_replaces_stale_cache(self):
        self.ns['USER_INFO_CACHE'][42] = {'username': 'old_handle', 'full_name': 'Old'}
        self.bot.get_chat.side_effect = None
        self.bot.get_chat.return_value = self.NS(id=42, username=None, full_name='Current')
        result = await self.ns['resolve_query_identity'](42, self.bot)
        self.assertEqual(result, ('Current', '无用户名'))
        self.assertEqual(self.ns['USER_INFO_CACHE'][42]['username'], '')
        self.bot.get_chat_member.assert_not_awaited()

    async def test_failed_lookup_keeps_structured_history_and_ignores_evidence_mentions(self):
        self.ns['USER_GROUP_STATS']['-1002_42'] = dict(
            user_id=42, chat_id=-1002, username='saved_handle', full_name='Saved', last_seen='2026-11-25')
        self.ns['GOD_BANNED_USERS']['42'] = {'info': 'Other @unrelated_bot', 'reason': 'UserName'}
        result = await self.ns['resolve_query_identity'](42, self.bot)
        self.assertEqual(result, ('Saved', '@saved_handle'))
        self.bot.get_chat_member.assert_awaited_once_with(-1002, 42)

    async def test_reply_identity_skips_network_and_escapes_card(self):
        user = self.NS(id=42, username='fixture_handle', full_name='<Name> & Co')
        card, _ = await self.ns['_query_user_risk_profile_base'](
            42, self.bot, True, chat_id=-1001, target_user=user)
        self.assertIn('&lt;Name&gt; &amp; Co', card)
        self.assertIn('@fixture_handle', card)
        self.bot.get_chat.assert_not_awaited()
        self.bot.get_chat_member.assert_not_awaited()

    async def test_wrong_user_is_rejected_and_group_attempts_are_bounded(self):
        for cid in range(-1010, -1000):
            self.ns['USER_GROUP_STATS'][f'{cid}_42'] = dict(user_id=42, chat_id=cid)
        self.bot.get_chat.side_effect = None
        self.bot.get_chat.return_value = self.NS(id=99, username='wrong', full_name='Wrong')
        result = await self.ns['resolve_query_identity'](
            42, self.bot, chat_id=-1001,
            target_user=self.NS(id=99, username='wrong', full_name='Wrong'))
        self.assertEqual(result, ('42', '用户名未获取'))
        self.assertEqual(self.bot.get_chat_member.await_count, 3)
        self.assertEqual(self.bot.get_chat_member.await_args_list[0].args, (-1001, 42))

    async def test_confirmed_missing_username_is_not_resurrected_from_history(self):
        self.ns['USER_INFO_CACHE'][42] = dict(username='', full_name='Current', username_known=True)
        self.ns['BANNED_USERS']['42'] = dict(username='stale_handle', full_name='Old')
        result = await self.ns['resolve_query_identity'](42, self.bot)
        self.assertEqual(result, ('Current', '无用户名'))

    async def test_evidence_username_is_never_used_as_target_identity(self):
        self.ns['GOD_BANNED_USERS']['42'] = {'info': 'Display Name @other_account'}
        result = await self.ns['resolve_query_identity'](42, self.bot)
        self.assertEqual(result, ('42', '用户名未获取'))


class TargetIdentityTests(unittest.IsolatedAsyncioTestCase):
    """加黑/加白与回执必须同时给出昵称和 @用户名。"""

    def setUp(self):
        import asyncio
        import re
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        self.NS, self.AsyncMock = NS, AsyncMock
        self.ns = dict(asyncio=asyncio, re=re, USER_INFO_CACHE={})
        nodes = [func('_is_placeholder_name'), func('_display_identity'),
                 func('resolve_target_identity')]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<target-identity>', 'exec'), self.ns)

    async def test_reply_source_needs_no_extra_lookup(self):
        user = self.NS(id=42, username='cnmb_9', full_name='一切随缘')
        bot = self.NS(get_chat=self.AsyncMock(side_effect=RuntimeError('offline')))
        name, handle = await self.ns['resolve_target_identity'](bot, 42, source_user=user)
        self.assertEqual((name, handle), ('一切随缘', '@cnmb_9'))
        bot.get_chat.assert_not_awaited()

    async def test_pure_id_lookup_falls_back_to_declared_unknown(self):
        bot = self.NS(get_chat=self.AsyncMock(side_effect=RuntimeError('offline')))
        name, handle = await self.ns['resolve_target_identity'](bot, 8395793382)
        self.assertEqual((name, handle), ('8395793382', '无用户名'))
        self.assertEqual(self.ns['USER_INFO_CACHE'], {})

    async def test_pure_id_lookup_uses_bot_profile(self):
        bot = self.NS(get_chat=self.AsyncMock(
            return_value=self.NS(id=42, username='cnmb_9', full_name='一切随缘')))
        name, handle = await self.ns['resolve_target_identity'](bot, 42)
        self.assertEqual((name, handle), ('一切随缘', '@cnmb_9'))

    def test_receipts_and_notices_render_handle(self):
        ban = ast.unparse(func('cmd_ban'))
        self.assertIn('用户标识', ban)
        self.assertIn('resolve_target_identity', ban)
        unban = ast.unparse(func('cmd_unban'))
        self.assertIn('target_label', unban)
        self.assertIn('resolve_target_identity', unban)
        receipt = ast.unparse(func('record_action_receipt'))
        self.assertIn('recv_label', receipt)
        self.assertIn('recv_handle', receipt)
        self.assertIn('resolve_target_identity', receipt)
        backend = ast.unparse(func('handle_god_blacklist_add'))
        self.assertIn('target_handle', backend)
        self.assertIn('resolve_target_identity', backend)
        # 人工干预卡片：昵称必须走统一超链接（有用户名 t.me，无用户名 tg://openmessage）。
        for name in ('cmd_ban', 'cmd_unban', 'record_action_receipt',
                     'send_direct_ban_notice', 'send_temporary_mute_notice',
                     'report_incomplete_review'):
            src = ast.unparse(func(name))
            self.assertIn('user_profile_link', src)
            self.assertNotIn("tg://user?id=", src)

    def test_no_double_at_or_id_as_handle(self):
        source = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertNotIn('@{user.username or user.id}', source)
        self.assertNotIn('@{user.username or \'无\'}', source)


class UserStubTests(unittest.TestCase):
    def test_stub_never_fabricates_name(self):
        node = func('_user_stub')
        ns = {'USER_INFO_CACHE': {}, '_is_placeholder_name': lambda x: str(x or '').startswith('用户_')}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<stub>', 'exec'), ns)
        self.assertEqual(ns['_user_stub'](555).full_name, '')


class AuditCardTests(unittest.TestCase):
    def test_real_name_overwrites_placeholder(self):
        src = ast.unparse(func('send_audit_log'))
        self.assertIn('ch_user.full_name', src)
        self.assertIn('display_name, user_handle = _display_identity', src)
        self.assertNotIn('if not full_name:', src)  # 旧门槛阻止真名覆盖，必须已移除

    def test_audit_card_uses_filtered_receipt_renderer(self):
        src = ast.unparse(func('send_audit_log'))
        self.assertIn('notification_format.receipt(receipts)', src)
        self.assertIn('ai_receipts_for', src)
        self.assertIn('<blockquote expandable>', src)


class AuditModelLabelTests(unittest.TestCase):
    """存证卡「审判AI模型」：只写模型名，不能写群名，也不能冒充未发生的调用。"""

    def load(self, trace):
        class FakeTrace:
            def __init__(self, value):
                self.value = value

            def get(self):
                return self.value

        ns = {'AI_TRACE': FakeTrace(trace)}
        exec(compile(ast.Module(body=[func('audit_ai_model_label')], type_ignores=[]),
                     '<model-label>', 'exec'), ns)
        return ns['audit_ai_model_label']

    def test_returns_model_name_only(self):
        label = self.load({'model': 'gpt-5.1-mini', 'provider': 'freepi'})
        # provider 与群名都不进卡片，只展示实际模型
        self.assertEqual(label(), 'gpt-5.1-mini')

    def test_rule_hit_is_reported_as_no_ai_call(self):
        self.assertEqual(self.load({'model': '-', 'provider': '-'})(), '未调用（规则引擎）')
        self.assertEqual(self.load({})(), '未调用（规则引擎）')

    def test_card_renders_the_field_through_the_helper(self):
        src = ast.unparse(func('send_audit_log'))
        self.assertIn('审判AI模型', src)
        self.assertIn('audit_ai_model_label()', src)
        self.assertIn('AI审判用时', src)
        self.assertIn('audit_ai_elapsed_label()', src)
        self.assertLess(src.index('审判AI模型'), src.index('AI审判用时'))


class AuditElapsedLabelTests(unittest.TestCase):
    """存证卡「AI审判用时」：只报本次审核的模型累计耗时，规则命中不编造用时。"""

    def load(self, total):
        class FakeTrace:
            def get(self):
                return total

        ns = {'AI_TRACE_TOTAL': FakeTrace()}
        exec(compile(ast.Module(body=[func('audit_ai_elapsed_label')], type_ignores=[]),
                     '<elapsed-label>', 'exec'), ns)
        return ns['audit_ai_elapsed_label']

    def test_accumulated_seconds_are_rendered(self):
        self.assertEqual(self.load(12.3456)(), '12.35s')
        self.assertEqual(self.load(1.2)(), '1.20s')

    def test_rule_engine_hit_is_reported_as_no_ai_call(self):
        self.assertEqual(self.load(0.0)(), '未调用（规则引擎）')
        self.assertEqual(self.load(None)(), '未调用（规则引擎）')

    def test_invalid_value_does_not_break_the_card(self):
        self.assertEqual(self.load('broken')(), '未调用（规则引擎）')


class DividerTests(unittest.TestCase):
    def test_cards_have_no_horizontal_rule_dividers(self):
        source = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertNotIn('━━━', source)


class ProfileCardTests(unittest.TestCase):
    def test_trusted_precedes_god_hit(self):
        src = ast.unparse(func('_query_user_risk_profile_base'))
        self.assertLess(src.index('is_trusted'), src.index('if hit_god:'))
        self.assertIn('已因白名单豁免', src)


class BackendAddBlacklistTests(unittest.TestCase):
    def test_no_fabricated_name(self):
        src = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertNotIn('full_name=username or f"用户_{uid}"', src)


if __name__ == '__main__':
    unittest.main()


class OperatorProfileLineTests(unittest.TestCase):
    """存证卡「操作人」：人工操作显示带超链接的管理员昵称，自动处置不得冒充人工。"""

    def setUp(self):
        import html
        import re
        ns = {'USER_INFO_CACHE': {}, 're': re, '_html': html}
        body = [func('_is_placeholder_name'), func('_display_identity'),
                func('user_profile_link'), func('operator_profile_line')]
        exec(compile(ast.Module(body=body, type_ignores=[]), '<operator-line>', 'exec'), ns)
        self.ns = ns
        self.f = ns['operator_profile_line']

    def test_human_operator_is_a_clickable_profile(self):
        op = type('UserStub', (), {
            'id': 5153827615, 'username': 'mojian_admin', 'full_name': '墨间管理员'})()
        line = self.f(op)
        self.assertIn('👮 <b>操作人</b>：', line)
        self.assertIn("<a href='https://t.me/mojian_admin'>墨间管理员</a>", line)
        self.assertIn('<code>5153827615</code>', line)

    def test_operator_without_username_uses_private_chat_link(self):
        op = type('UserStub', (), {'id': 5153827615, 'username': '', 'full_name': '无名管理员'})()
        line = self.f(op)
        self.assertIn("<a href='tg://openmessage?chat_id=5153827615'>无名管理员</a>", line)

    def test_dict_operator_is_supported(self):
        line = self.f({'id': 7, 'username': 'dict_admin', 'full_name': '字典管理员'})
        self.assertIn('https://t.me/dict_admin', line)

    def test_automatic_action_never_fabricates_an_operator(self):
        for operator in (None, {}, {'id': 0}):
            line = self.f(operator)
            self.assertIn('自动处置', line)
            self.assertNotIn('<a href=', line)


class ChatLinkTests(unittest.TestCase):
    """群组/频道跳转：公开用户名走 t.me，私密群走 tg://openmessage?chat_id=。"""

    def setUp(self):
        import re
        from types import SimpleNamespace as NS
        ns = {'re': re, 'CHAT_USERNAMES': {}, 'group_control': NS(states={})}
        exec(compile(ast.Module(body=[func('get_chat_link')], type_ignores=[]),
                     '<chat-link>', 'exec'), ns)
        self.ns = ns
        self.f = ns['get_chat_link']

    def test_public_group_uses_username(self):
        self.assertEqual(self.f(-1001154338447, '@helper_tools'), 'https://t.me/helper_tools')

    def test_public_group_username_can_come_from_cache(self):
        self.ns['CHAT_USERNAMES'][-1001154338447] = 'helper_tools'
        self.assertEqual(self.f(-1001154338447), 'https://t.me/helper_tools')

    def test_private_group_uses_openmessage_not_web_path(self):
        link = self.f(-1003888375175)
        self.assertEqual(link, 'tg://openmessage?chat_id=-1003888375175')
        self.assertNotIn('t.me/c/', link)

    def test_invalid_username_falls_back_to_private_link(self):
        self.assertEqual(self.f(-1004452532992, '群名未获取'),
                         'tg://openmessage?chat_id=-1004452532992')


class AuditCardOperatorAndGroupTests(unittest.IsolatedAsyncioTestCase):
    """存证卡必须同时给出「谁操作的」和带 @用户名的群组超链接。"""

    def load(self, **extra):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock, Mock
        import asyncio
        import html
        import re
        ns = dict(config={'log_channel': '@fixture_sink'}, _html=html, asyncio=asyncio, re=re,
                  USER_INFO_CACHE={}, CHAT_USERNAMES={-1001154338447: 'helper_tools'},
                  CHAT_TITLES={}, logger=Mock(), group_control=NS(states={}),
                  get_chat_title=lambda cid: '辅助助手工具箱交流群',
                  get_next_audit_seq=lambda: 1,
                  beijing_now=lambda: __import__('datetime').datetime.now(
                      __import__('datetime').timezone.utc),
                  audit_ai_model_label=lambda: 'fixture-model',
                  audit_ai_elapsed_label=lambda: '1.20s',
                  record_action_receipt=AsyncMock())
        ns.update(extra)
        body = [func('_is_placeholder_name'), func('_display_identity'),
                func('user_profile_link'), func('operator_profile_line'),
                func('get_chat_link'), func('send_audit_log')]
        exec(compile(ast.Module(body=body, type_ignores=[]), '<audit-card>', 'exec'), ns)
        bot = NS(get_chat=AsyncMock(), send_message=AsyncMock(return_value=NS(message_id=1)),
                 edit_message_text=AsyncMock())
        user = NS(id=2034182494, full_name='招聘唐晚晚', username='wI1uZ1nX')
        return ns, bot, user

    async def test_card_names_the_human_operator_and_public_group(self):
        ns, bot, user = self.load()
        operator = type('Admin', (), {'id': 5153827615, 'username': 'mojian_admin',
                                      'full_name': '墨间管理员'})()
        await ns['send_audit_log'](bot, '辅助助手工具箱交流群', -1001154338447, user,
                                   '永久封禁', '广告', '', operator=operator)
        text = bot.send_message.call_args.kwargs['text']
        self.assertIn('👮 <b>操作人</b>：', text)
        self.assertIn('https://t.me/mojian_admin', text)
        self.assertIn('>墨间管理员</a>', text)
        self.assertIn('(@helper_tools)', text)
        self.assertIn('href="https://t.me/helper_tools"', text)

    async def test_card_without_operator_reports_automatic_action(self):
        ns, bot, user = self.load()
        await ns['send_audit_log'](bot, '辅助助手工具箱交流群', -1001154338447, user,
                                   '永久封禁', '词库命中', '')
        text = bot.send_message.call_args.kwargs['text']
        self.assertIn('自动处置', text)
        self.assertNotIn('👮', text)

    async def test_rule_hit_names_the_rule_library(self):
        ns, bot, user = self.load()
        await ns['send_audit_log'](bot, '辅助助手工具箱交流群', -1001154338447, user,
                                   '永久封禁', '命中实锤词库', '', auto_cause='词库规则 · 专属简介库')
        text = bot.send_message.call_args.kwargs['text']
        self.assertIn('自动处置（词库规则 · 专属简介库）', text)

    async def test_ai_verdict_names_the_model(self):
        ns, bot, user = self.load()
        await ns['send_audit_log'](bot, '辅助助手工具箱交流群', -1001154338447, user,
                                   '临时禁言', 'AI风控判定资料违规', '',
                                   auto_cause='AI 判定 · gpt-5.1-mini')
        text = bot.send_message.call_args.kwargs['text']
        self.assertIn('自动处置（AI 判定 · gpt-5.1-mini）', text)
        self.assertNotIn('规则引擎/模型', text)

    async def test_auto_cause_is_html_escaped(self):
        ns, bot, user = self.load()
        await ns['send_audit_log'](bot, '辅助助手工具箱交流群', -1001154338447, user,
                                   '永久封禁', '词库命中', '',
                                   auto_cause='词库<b>规则</b>')
        text = bot.send_message.call_args.kwargs['text']
        self.assertIn('自动处置（词库&lt;b&gt;规则&lt;/b&gt;）', text)
        self.assertNotIn('<b>规则</b>）', text)


class NotificationFormatLinkTests(unittest.TestCase):
    """逐群回执：私密群必须渲染成 tg://openmessage 可点击链接。"""

    def test_private_chat_link_is_rendered_as_anchor(self):
        import notification_format as fmt
        from action_result import ActionResult
        result = ActionResult('ban', [{'chat_id': -1003888375175, 'title': 'S5公益代理',
                                       'status': 'banned', 'reason': ''}])
        parts = fmt.action_result(result, chat_link=lambda cid: f'tg://openmessage?chat_id={cid}')
        joined = '\n'.join(parts)
        self.assertIn('href="tg://openmessage?chat_id=-1003888375175"', joined)
        self.assertIn('S5公益代理', joined)


class AutoCauseWiringTests(unittest.TestCase):
    """自动处置归因必须由判定点显式传入，不能靠模型残留推断。"""

    def test_rule_and_ai_decisions_pass_explicit_cause(self):
        speech = ast.unparse(func('tg_message_handler'))
        self.assertIn('词库规则 · 广告词库', speech)
        self.assertIn('词库规则 · 专属简介库', speech)
        self.assertIn("'AI 判定 · ' + audit_ai_model_label()", speech)
        self.assertIn('词库规则 · 实锤词库', speech)
        self.assertIn('跨群黑名单库 · 历史判定', speech)
        self.assertIn('策略规则 · 未授权外部机器人', speech)

        join = ast.unparse(func('_inspect_new_member'))
        self.assertIn('词库规则 · 违规昵称库', join)
        self.assertIn('词库规则 · 专属简介库', join)
        self.assertIn('规则 · 表情状态黑名单', join)
        self.assertIn('外部名单 · 杀神黑名单库', join)
        self.assertIn('AI 判定 · ', join)

    def test_cards_carry_the_cause_through_every_render(self):
        punish = ast.unparse(func('_punish'))
        self.assertIn("'auto_cause': cause", punish)
        self.assertIn('auto_cause=cause', punish)
        mute = ast.unparse(func('send_temporary_mute_notice'))
        self.assertIn("auto_cause=record.get('auto_cause')", mute)
        direct = ast.unparse(func('send_direct_ban_notice'))
        self.assertIn("auto_cause=(outcome or {}).get('auto_cause')", direct)
        for name in ('update_ban_progress', 'update_ban_result'):
            self.assertIn("auto_cause=(outcome or {}).get('auto_cause')",
                          ast.unparse(func(name)))
        finalize = ast.unparse(func('_finalize_ban'))
        self.assertIn("auto_cause=info.get('auto_cause')", finalize)
        recorder = ast.unparse(func('record_audit'))
        self.assertIn('auto_cause=auto_cause', recorder)

    def test_mute_record_persists_cause_for_timeout_upgrade(self):
        punish = ast.unparse(func('_punish'))
        self.assertIn("'auto_cause': cause", punish)


class ManualActionAttributionTests(unittest.TestCase):
    """人工入口的存证卡必须署名管理员；自动入口必须带归因，不能两样都缺。"""

    TARGETS = ('blacklist_user', 'whitelist_user', 'unban_user_everywhere')

    def audited_calls(self, name):
        """返回函数内所有 blacklist/whitelist/unban 调用的关键字集合。"""
        tree = ast.parse(ast.unparse(func(name)))
        found = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            label = fn.id if isinstance(fn, ast.Name) else getattr(fn, 'attr', '')
            if label in self.TARGETS:
                found.append({kw.arg for kw in node.keywords})
        return found

    def test_group_manual_commands_sign_the_admin(self):
        calls = self.audited_calls('tg_message_handler')
        self.assertGreaterEqual(len(calls), 2)
        for keywords in calls:
            self.assertTrue(keywords & {'operator', 'auto_cause'},
                            f'存证动作缺少来源归因: {keywords}')

    def test_review_card_manual_actions_sign_the_admin(self):
        for keywords in self.audited_calls('incomplete_review_callback'):
            self.assertTrue(keywords & {'operator', 'auto_cause'}, keywords)

    def test_backend_blacklist_and_unban_sign_the_admin(self):
        for name in ('handle_blacklist_add', 'handle_blacklist_remove'):
            calls = self.audited_calls(name)
            self.assertTrue(calls, name)
            for keywords in calls:
                self.assertIn('operator', keywords)

    def test_self_service_unban_carries_auto_cause(self):
        calls = self.audited_calls('sticker_return_gate')
        self.assertTrue(calls)
        for keywords in calls:
            self.assertIn('auto_cause', keywords)
