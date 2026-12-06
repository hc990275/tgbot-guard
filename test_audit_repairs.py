"""Behavior tests of unchanged production functions; no real settings, keys or API calls."""
import ast
import asyncio
from collections import deque
from contextvars import ContextVar
from datetime import datetime, timezone
import html
import json
from pathlib import Path
import re
import tempfile
import subprocess
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import review_diagnostics

SOURCE = Path(__file__).with_name('app.py').read_text('utf-8')
TREE = ast.parse(SOURCE)


def load(ns, *names):
    import review_diagnostics
    ns.setdefault('review_diagnostics', review_diagnostics)
    ns.setdefault('config', {'admin_tg_id': 99})
    ns.setdefault('InlineKeyboardMarkup', lambda buttons: buttons)
    ns.setdefault('InlineKeyboardButton', lambda text, **kw: NS(text=text, **kw))
    ns.setdefault('_user_stub', lambda uid: NS(id=uid, username='', full_name='后台管理员'))
    def mark(code, stage, error=''):
        ns['review_uncertain'].set(True)
        review_diagnostics.record(code, stage, error)
    ns.setdefault('mark_review_failure', mark)
    # 人工复核卡片：昵称必须是可点击资料链接（有用户名走 t.me，否则 tg://openmessage）。
    ns.setdefault('user_profile_link', lambda uid, username='', name='': (
        f"<a href='https://t.me/{username}'>{name or uid}</a>" if username
        else f"<a href='tg://openmessage?chat_id={uid}'>{name or uid}</a>"))
    nodes = [node for node in TREE.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name in names]
    assert len(nodes) == len(names), names
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<production-repair>', 'exec'), ns)
    return ns


def handler_fixture(*, previous=0, fast=False, trusted=False, text='普通内容', emoji=False, edited=False):
    user = NS(id=42, username='fixture', full_name='Fixture', is_bot=False)
    chat = NS(id=-1001, type='supergroup', username=None, title='Fixture')
    msg = NS(from_user=user, chat=chat, text=text, caption=None, sender_chat=None,
             reply_to_message=None, message_id=51, date=datetime.now(timezone.utc),
             entities=[NS(type='custom_emoji', custom_emoji_id='blocked')] if emoji else [],
             caption_entities=(), api_kwargs={}, delete=AsyncMock(return_value=True))
    bot = NS(id=9, username='fixture_bot', get_chat=AsyncMock(return_value=NS(bio='')),
             get_chat_member=AsyncMock(return_value=NS(status='member')),
             ban_chat_sender_chat=AsyncMock(return_value=True))
    ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object), time=time, datetime=datetime,
              timezone=timezone, deque=deque, re=re, ROOT=Path('/not-used'),
              config={'admin_tg_id':99, 'trusted':[42] if trusted else [], 'ad_policy':{}},
              USER_GROUP_STATS={'-1001_42':{'total_msgs':previous, 'today_msgs':0}},
              USER_CHAT_HISTORY={}, USER_INFO_CACHE={}, CHAT_USERNAMES={}, CHAT_TITLES={},
              FAST_TRACK={'42':'synthetic'} if fast else {}, BANNED_USERS={}, bio_cache={}, PROFILE_TTL=300,
              fast_track=NS(DEFAULT_NOTE='synthetic', save=Mock(), is_member=lambda data,uid:str(uid) in data),
              emoji_status=NS(is_blocked=lambda data,eid:'blocked note' if eid=='blocked' else None),
              EMOJI_STATUS_BLOCK={}, MessageEntity=NS(CUSTOM_EMOJI='custom_emoji'),
              get_emoji_status_id=AsyncMock(return_value=''),
              logger=Mock(), fmt_chat=lambda c:'fixture',
              beijing_now=lambda:datetime.now(timezone.utc),
              extract_mention_keys=lambda *args:[], schedule_history_flush=Mock(),
              get_linked_chat_id=AsyncMock(return_value=0), rich_message_data=lambda m:m.api_kwargs.get('rich_message', {}),
              rich_message_block_count=lambda m:0,
              extract_full_message_text=lambda m:(m.text or '', []),
              is_manager=AsyncMock(return_value=False), is_chat_admin=AsyncMock(return_value=False),
              group_control=NS(command=AsyncMock(return_value=False), active=AsyncMock(return_value=True),
                               generation=0, states={}),
              format_review_log=Mock(return_value='review'), record_stat=Mock(),
              ensure_permanent_ban=AsyncMock(), spawn=lambda coro:coro.close(), send_audit_log=AsyncMock(),
              punish=AsyncMock(), match_any_rule_library=Mock(return_value=''),
              is_god_banned=lambda uid:(False,''), whitelist_hit=lambda text:'',
              BLOCK_NON_MEMBER_FORWARDS=True, DELETE_FORWARDS=False, ALLOW_MEMBER_FORWARDS=True,
              message_review_context=lambda m:'', match_bio_keywords=lambda bio:'',
              review_scope=ContextVar('scope', default=None), review_uncertain=ContextVar('uncertain', default=False),
              get_user_group_stats=lambda *args:{},
              evaluate_text=AsyncMock(return_value=(False,'',None)),
              evaluate_message_context=AsyncMock(return_value=(False,'','not_checked')),
              quoted_promotion_abuse=lambda *args:'', review_quoted_promotion=AsyncMock(return_value=''),
              rich_commercial_structure_hint=lambda *args,**kwargs:'', report_incomplete_review=AsyncMock(),
              pure_sticker_pass=lambda *args, **kwargs: False,
              IMAGE_REVIEW_ENABLED=False, IMAGE_REVIEW_PER_MINUTE=0,
              review_image_message=AsyncMock(), report_image_suspect=AsyncMock(),
              audit_ai_model_label=lambda: 'fixture-model')
    load(ns, 'record_user_group_activity', 'extract_custom_emoji_ids', 'blocked_message_emoji', 'tg_message_handler')
    update = NS(message=None if edited else msg, edited_message=msg if edited else None)
    return ns, msg, user, chat, update, NS(bot=bot)


class MessagePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_blacklisted_command_cannot_bypass_guard(self):
        class Stop(Exception):
            pass
        ns=dict(BANNED_USERS={'42':{}},review_release_exempt=lambda uid:False,
                is_manager=AsyncMock(return_value=False),group_control=NS(active=AsyncMock(return_value=True)),
                delete_review_message=AsyncMock(),ensure_permanent_ban=AsyncMock(),logger=Mock(),
                ApplicationHandlerStop=Stop)
        load(ns,'blacklist_command_gate')
        msg=NS(sender_chat=None,text='/unregistered ad')
        update=NS(effective_message=msg,effective_user=NS(id=42),effective_chat=NS(id=-1))
        with self.assertRaises(Stop):
            await ns['blacklist_command_gate'](update,NS(bot=object()))
        ns['delete_review_message'].assert_awaited_once()
        ns['ensure_permanent_ban'].assert_awaited_once()

    async def test_sixth_message_keeps_exact_global_exemption_including_emoji(self):
        ns,msg,_,_,update,ctx = handler_fixture(previous=5, emoji=True)
        ns['match_any_rule_library'].return_value = 'formal library hit'
        await ns['tg_message_handler'](update,ctx)
        self.assertEqual(ns['USER_GROUP_STATS']['-1001_42']['total_msgs'],6)
        self.assertIn('42',ns['FAST_TRACK'])
        ns['get_emoji_status_id'].assert_not_awaited()
        ns['match_any_rule_library'].assert_not_called()
        ns['evaluate_text'].assert_not_awaited()
        ns['punish'].assert_not_awaited()

    async def test_trusted_remains_exempt_without_gaining_admin_rights(self):
        ns,msg,_,_,update,ctx = handler_fixture(trusted=True,emoji=True)
        await ns['tg_message_handler'](update,ctx)
        ns['get_emoji_status_id'].assert_not_awaited()
        ns['punish'].assert_not_awaited()

    async def test_body_blacklisted_emoji_auto_bans_without_ai_or_profile_api(self):
        ns,msg,_,_,update,ctx=handler_fixture(emoji=True)
        await ns['tg_message_handler'](update,ctx)
        ns['punish'].assert_awaited_once()
        self.assertTrue(ns['punish'].call_args.kwargs['direct_ban'])
        ns['get_emoji_status_id'].assert_not_awaited()
        ns['evaluate_text'].assert_not_awaited()

    async def test_changed_profile_emoji_is_checked_on_speech_and_edit(self):
        for edited in (False,True):
            ns,msg,_,_,update,ctx=handler_fixture(edited=edited)
            ns['get_emoji_status_id'].return_value='blocked'
            await ns['tg_message_handler'](update,ctx)
            self.assertTrue(ns['punish'].call_args.kwargs['direct_ban'])
            ns['evaluate_text'].assert_not_awaited()

    async def test_rich_custom_emoji_uses_same_blacklist(self):
        ns,msg,_,_,update,ctx=handler_fixture()
        msg.api_kwargs={'rich_message':{'blocks':[{'type':'paragraph','text':[
            {'type':'bold','text':[{'type':'custom_emoji','custom_emoji_id':'blocked'}]}]}]}}
        await ns['tg_message_handler'](update,ctx)
        self.assertTrue(ns['punish'].call_args.kwargs['direct_ban'])

    async def test_mentions_and_replies_no_longer_bypass_own_blacklist(self):
        ns,msg,_,_,update,ctx=handler_fixture(text='推广 @fixture_bot')
        ns['BANNED_USERS']['42']={'reason':'synthetic','chat_title':'fixture'}
        msg.reply_to_message=NS(from_user=NS(id=9))
        await ns['tg_message_handler'](update,ctx)
        msg.delete.assert_awaited_once()
        ns['ensure_permanent_ban'].assert_awaited_once()
        ns['evaluate_text'].assert_not_awaited()

    async def test_unknown_ai_alerts_admin_without_claiming_punishment(self):
        ns,msg,_,_,update,ctx=handler_fixture()
        async def unknown(*args,**kwargs):
            ns['review_uncertain'].set(True)
            return False,'',None
        ns['evaluate_text'].side_effect=unknown
        await ns['tg_message_handler'](update,ctx)
        ns['report_incomplete_review'].assert_awaited_once()
        ns['punish'].assert_not_awaited()

    async def test_external_channel_uses_sender_chat_api_not_fake_user_ban(self):
        ns,msg,user,_,update,ctx=handler_fixture()
        user.id=136817688
        msg.sender_chat=NS(id=-9001)
        await ns['tg_message_handler'](update,ctx)
        ctx.bot.ban_chat_sender_chat.assert_awaited_once_with(-1001,-9001)
        ns['ensure_permanent_ban'].assert_not_awaited()

    async def test_incomplete_review_forwards_original_to_evidence_chat_with_actions(self):
        class Query:
            def __init__(self, data):
                self.data = data
                self.answers = []
                self.edited = []
            async def answer(self, text, **kwargs):
                self.answers.append((text, kwargs))
            async def edit_message_text(self, text, **kwargs):
                self.edited.append((text, kwargs))
        class Keyboard:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard
        ns = dict(config={'admin_tg_id': 99, 'log_channel': '@sink'},
                  Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  InlineKeyboardMarkup=Keyboard,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                  time=time, logger=Mock(), _html=html, asyncio=asyncio, USER_INFO_CACHE={},
                  _display_identity=lambda uid, username='', full_name='': (
                      full_name or f'用户{uid}', f'@{username}' if username else '无用户名'),
                  user_profile_link=lambda uid, username='', name='': (
                      f"<a href='https://t.me/{str(username).lstrip('@')}'>{name or uid}</a>"),
                  _is_placeholder_name=lambda name: False,
                  resolve_target_identity=AsyncMock(return_value=('Fixture', '@fixture')),
                  review_diagnostics=NS(
                       message_type=lambda msg: '文字', describe=lambda entries: '证据不符',
                       profile_insufficient_only=review_diagnostics.profile_insufficient_only),
                  observability=NS(current_id=lambda: 'abc123', mark_review=Mock(), bind=Mock(return_value='fixture_token'), reset=Mock()),
                  INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={},
                  is_manager=AsyncMock(return_value=True),
                  is_source_manager=AsyncMock(return_value=True), reply_action_receipt=AsyncMock(),
                  blacklist_user=AsyncMock(return_value=2),
                  whitelist_user=AsyncMock(return_value=1),
                  check_specific_message=AsyncMock(return_value={'checked': True, 'is_ad': True,
                      'reasons': ['规则命中'], 'source': 'rules'}))
        load(ns, 'report_incomplete_review', 'incomplete_review_callback')
        msg = NS(message_id=200136, chat=NS(id=-1002678342338), delete=AsyncMock())
        bot = NS(send_message=AsyncMock(),
                 forward_message=AsyncMock(return_value=NS(message_id=9001)))
        await ns['report_incomplete_review'](bot, -1002678342338, 9120526343,
                                             '人工检查', msg=msg,
                                             diagnostics=(('evidence_mismatch', 'profile_context', ''),))
        bot.forward_message.assert_awaited_once()
        self.assertEqual(bot.forward_message.call_args.kwargs['chat_id'], '@sink')
        self.assertEqual(bot.forward_message.call_args.kwargs['from_chat_id'], -1002678342338)
        self.assertEqual(bot.forward_message.call_args.kwargs['message_id'], 200136)
        card = bot.send_message.call_args_list[-1]
        self.assertEqual(card.args[0], '@sink')
        self.assertEqual(card.kwargs['reply_to_message_id'], 9001)
        labels = [button.text for row in card.kwargs['reply_markup'].inline_keyboard for button in row]
        self.assertEqual(labels, ['仅复审 · 不处罚不入库', '复审并处置 · 违规则删封',
                                  '加黑 · 移白并全群封禁', '加白 · 移黑并全群解封'])
        self.assertIn('未识别', card.args[1])
        self.assertEqual(card.kwargs['parse_mode'], 'HTML')
        targets = [call.args[0] for call in bot.send_message.call_args_list]
        self.assertNotIn(99, targets)
        self.assertTrue(all(target == '@sink' for target in targets))
        self.assertIn('abc123', ns['INCOMPLETE_REVIEW_MESSAGES'])

        query = Query('irv_review:abc123')
        await ns['incomplete_review_callback'](
            NS(callback_query=query, effective_user=NS(id=99), effective_chat=NS(id=-100, type='supergroup')),
            NS(bot=bot))
        self.assertTrue(query.edited)
        self.assertIn('广告违规', query.edited[0][0])
        ns['check_specific_message'].assert_awaited_once()
        self.assertIn('abc123', ns['INCOMPLETE_REVIEW_MESSAGES'])

        query = Query('irv_ban:abc123')
        await ns['incomplete_review_callback'](
            NS(callback_query=query, effective_user=NS(id=99), effective_chat=NS(id=-100, type='supergroup')),
            NS(bot=bot))
        ns['blacklist_user'].assert_awaited_once()
        msg.delete.assert_awaited_once()
        self.assertNotIn('abc123', ns['INCOMPLETE_REVIEW_MESSAGES'])

        ns['INCOMPLETE_REVIEW_ALERTS'].clear()
        await ns['report_incomplete_review'](bot, -1002678342338, 9120526343, '人工检查',
                                             msg=msg, diagnostics=())
        query = Query('irv_wl:abc123')
        await ns['incomplete_review_callback'](
            NS(callback_query=query, effective_user=NS(id=99), effective_chat=NS(id=-100, type='supergroup')),
            NS(bot=bot))
        ns['whitelist_user'].assert_awaited_once()
        self.assertNotIn('abc123', ns['INCOMPLETE_REVIEW_MESSAGES'])

    async def test_incomplete_review_falls_back_to_copy_message(self):
        class Keyboard:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard
        ns = dict(config={'log_channel': '@sink'}, logger=Mock(), _html=html,
                  InlineKeyboardMarkup=Keyboard,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                   time=time, review_diagnostics=NS(
                       message_type=lambda msg: '文字', describe=lambda entries: '格式错误',
                       profile_insufficient_only=review_diagnostics.profile_insufficient_only),
                  observability=NS(current_id=lambda: 'trace1', mark_review=Mock()),
                  INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={})
        load(ns, 'report_incomplete_review')
        bot = NS(send_message=AsyncMock(),
                 forward_message=AsyncMock(side_effect=RuntimeError('Bad Request: MESSAGE_CANNOT_BE_FORWARDED')),
                 copy_message=AsyncMock(return_value=NS(message_id=7001)))
        msg = NS(message_id=555, chat=NS(id=-1001), text='支付宝微信收钱 9000')
        await ns['report_incomplete_review'](bot, -1001, 42, '人工检查', msg=msg,
                                             diagnostics=(('invalid_response', 'text', 'x'),))
        bot.copy_message.assert_awaited_once()
        card = bot.send_message.call_args
        self.assertEqual(card.args[0], '@sink')
        self.assertEqual(card.kwargs['reply_to_message_id'], 7001)
        self.assertIn('未识别', card.args[1])
        self.assertNotIn('原文摘要', card.args[1])
        self.assertIn('trace1', ns['INCOMPLETE_REVIEW_MESSAGES'])
        self.assertTrue(any('MESSAGE_CANNOT_BE_FORWARDED' in str(call)
                            for call in ns['logger'].warning.call_args_list))

    async def test_incomplete_review_card_shows_group_and_username(self):
        class Keyboard:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard
        ns = dict(config={'log_channel': '@sink'}, logger=Mock(), _html=html,
                  InlineKeyboardMarkup=Keyboard,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                   time=time, review_diagnostics=NS(
                       message_type=lambda msg: '图片 / 附说明文字',
                       describe=lambda entries: '证据不符',
                       profile_insufficient_only=review_diagnostics.profile_insufficient_only),
                  observability=NS(current_id=lambda: 'trace3', mark_review=Mock()),
                  INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={},
                  CHAT_TITLES={-1002678342338: '海湖庄园'},
                  CHAT_USERNAMES={-1002678342338: 'hailake'},
                  get_chat_link=lambda cid, uname: 'https://t.me/hailake',
                  USER_INFO_CACHE={},
                  _display_identity=lambda uid, un, fn: ('Justin Murphy', '@justin_m'))
        load(ns, 'report_incomplete_review')
        bot = NS(send_message=AsyncMock(),
                 forward_message=AsyncMock(side_effect=Exception('Message_id_invalid')),
                 copy_message=AsyncMock(side_effect=Exception('Message_id_invalid')))
        sender = NS(id=9278633516, username='justin_m', full_name='Justin Murphy')
        msg = NS(message_id=200816, chat=NS(id=-1002678342338, title='海湖庄园'),
                 from_user=sender, caption='第一行广告\n第二行')
        await ns['report_incomplete_review'](bot, -1002678342338, 9278633516, '人工检查',
                                             msg=msg,
                                             diagnostics=(('evidence_mismatch', 'text', ''),))
        card = bot.send_message.call_args.args[1]
        self.assertIn('🏰 群组：<a href=', card)
        self.assertIn('海湖庄园', card)
        self.assertIn('https://t.me/hailake', card)
        self.assertIn('Justin Murphy', card)
        self.assertIn('@justin_m', card)
        self.assertIn('https://t.me/justin_m', card)
        self.assertNotIn('tg://user?id=', card)
        self.assertIn('第一行广告\n第二行', card)

    async def test_incomplete_review_excerpt_marks_truncation(self):
        class Keyboard:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard
        ns = dict(config={'log_channel': '@sink'}, logger=Mock(), _html=html,
                  InlineKeyboardMarkup=Keyboard,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                   time=time, review_diagnostics=NS(
                       message_type=lambda msg: '文字', describe=lambda entries: '格式错误',
                       profile_insufficient_only=review_diagnostics.profile_insufficient_only),
                  observability=NS(current_id=lambda: 'trace4', mark_review=Mock()),
                  INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={})
        load(ns, 'report_incomplete_review')
        bot = NS(send_message=AsyncMock(),
                 forward_message=AsyncMock(side_effect=Exception('gone')),
                 copy_message=AsyncMock(side_effect=Exception('gone')))
        msg = NS(message_id=557, chat=NS(id=-1001), text='长' * 800)
        await ns['report_incomplete_review'](bot, -1001, 42, '人工检查', msg=msg,
                                             diagnostics=(('invalid_response', 'text', 'x'),))
        card = bot.send_message.call_args.args[1]
        self.assertIn('原文摘要', card)
        self.assertIn('<blockquote>', card)
        self.assertIn('原文共 800 字', card)
        self.assertIn('长' * 600, card)
        self.assertNotIn('长' * 601, card)

    async def test_incomplete_review_includes_ai_receipt(self):
        class Keyboard:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard
        ns = dict(config={'log_channel': '@sink'}, logger=Mock(), _html=html,
                  InlineKeyboardMarkup=Keyboard,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                   time=time, review_diagnostics=NS(
                       message_type=lambda msg: '文字',
                       describe=lambda entries: '模型返回格式错误',
                       profile_insufficient_only=review_diagnostics.profile_insufficient_only),
                  observability=NS(current_id=lambda: 'trace5', mark_review=Mock()),
                  INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={},
                  ai_receipts_for=lambda tr: {
                      'text': '{"is_ad": true, "reason": "发布<b>洗钱</b>广告"}'})
        load(ns, 'report_incomplete_review')
        bot = NS(send_message=AsyncMock(),
                 forward_message=AsyncMock(side_effect=Exception('gone')),
                 copy_message=AsyncMock(side_effect=Exception('gone')))
        msg = NS(message_id=558, chat=NS(id=-1001), text='来做洗钱 一小时三千')
        await ns['report_incomplete_review'](bot, -1001, 42, '人工检查', msg=msg,
                                             diagnostics=(('invalid_response', 'text', 'x'),))
        card = bot.send_message.call_args.args[1]
        self.assertIn('AI回执（原始判定）', card)
        self.assertIn('广告：是', card)
        self.assertNotIn('is_ad', card)
        self.assertIn('<blockquote expandable>', card)
        self.assertIn('<blockquote>', card)
        self.assertIn('发布&lt;b&gt;洗钱&lt;/b&gt;广告', card)
        self.assertNotIn('<b>洗钱</b>', card)
        self.assertIn('📄 原文摘要', card)
        self.assertLess(card.index('AI回执'), card.index('原文摘要'))

    async def test_incomplete_review_card_keeps_excerpt_when_forward_and_copy_fail(self):
        class Keyboard:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard
        ns = dict(config={'log_channel': '@sink'}, logger=Mock(), _html=html,
                  InlineKeyboardMarkup=Keyboard,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                   time=time, review_diagnostics=NS(
                       message_type=lambda msg: '文字', describe=lambda entries: '格式错误',
                       profile_insufficient_only=review_diagnostics.profile_insufficient_only),
                  observability=NS(current_id=lambda: 'trace2', mark_review=Mock()),
                  INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={})
        load(ns, 'report_incomplete_review')
        bot = NS(send_message=AsyncMock(),
                 forward_message=AsyncMock(side_effect=Exception('forward denied')),
                 copy_message=AsyncMock(side_effect=Exception('copy denied')))
        msg = NS(message_id=556, chat=NS(id=-1001), text='广告 <b>& 支付宝')
        await ns['report_incomplete_review'](bot, -1001, 42, '人工检查', msg=msg,
                                             diagnostics=(('invalid_response', 'text', 'x'),))
        bot.copy_message.assert_awaited_once()
        card = bot.send_message.call_args
        self.assertEqual(card.args[0], '@sink')
        self.assertIsNone(card.kwargs['reply_to_message_id'])
        self.assertIn('未识别', card.args[1])
        self.assertIn('原文摘要', card.args[1])
        self.assertIn('&lt;b&gt;', card.args[1])
        self.assertIn('trace2', ns['INCOMPLETE_REVIEW_MESSAGES'])

    async def test_join_service_message_does_not_forward_original(self):
        ns = dict(config={'admin_tg_id': 99, 'log_channel': '@sink'},
                  Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  InlineKeyboardMarkup=lambda x: x,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw),
                  time=time, logger=Mock(), _html=html,
                   review_diagnostics=NS(message_type=lambda msg: '入群服务消息',
                                         describe=lambda entries: '资料审核未完成',
                                         profile_insufficient_only=review_diagnostics.profile_insufficient_only),
                  observability=NS(current_id=lambda: 'x123', mark_review=Mock()),
                  INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={})
        load(ns, 'report_incomplete_review')
        bot = NS(send_message=AsyncMock(), forward_message=AsyncMock())
        msg = NS(message_id=1, chat=NS(id=-1))
        await ns['report_incomplete_review'](bot, -1, 42, '进群资料审核未完成',
                                             msg=msg, diagnostics=(('profile_read_failed', 'profile', ''),))
        bot.forward_message.assert_not_awaited()
        self.assertFalse(ns['INCOMPLETE_REVIEW_MESSAGES'])
        sent = bot.send_message.call_args
        self.assertEqual(sent.args[0], '@sink')
        self.assertIn('未识别', sent.args[1])
        self.assertNotIn(99, [call.args[0] for call in bot.send_message.call_args_list])

    async def test_incomplete_review_buttons_require_manager(self):
        class Query:
            def __init__(self, data):
                self.data = data
                self.answers = []
            async def answer(self, text, **kwargs):
                self.answers.append(text)
        ns = dict(INCOMPLETE_REVIEW_MESSAGES={'abc123': (object(), 9120526343, -100, time.time())},
                  Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  is_source_manager=AsyncMock(return_value=False),
                  blacklist_user=AsyncMock(), whitelist_user=AsyncMock(), check_specific_message=AsyncMock())
        load(ns, 'incomplete_review_callback')
        query = Query('irv_ban:abc123')
        await ns['incomplete_review_callback'](
            NS(callback_query=query, effective_user=NS(id=1), effective_chat=NS(id=-100, type='supergroup')),
            NS(bot=object()))
        self.assertIn('管理员', query.answers[0])
        ns['blacklist_user'].assert_not_awaited()
        ns['whitelist_user'].assert_not_awaited()
        ns['check_specific_message'].assert_not_awaited()

    async def test_at_analyze_forwards_original_with_analysis_and_deletes_only_command(self):
        class Keyboard:
            def __init__(self, inline_keyboard):
                self.inline_keyboard = inline_keyboard
        result = {'checked': True, 'is_ad': True, 'source': '本地词库/规则',
                  'reasons': ['命中正式词库：刷单'], 'evidence': '手机就能做刷单'}
        ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  config={'admin_tg_id': 5153827615, 'log_channel': '@sink'},
                  review_diagnostics=NS(message_type=lambda msg: '文字 / 附说明文字'),
                  observability=NS(current_id=lambda: 'trace123'),
                  check_specific_message=AsyncMock(return_value=result),
                  rich_message_data=lambda msg: {},
                  extract_full_message_text=lambda msg: ('手机就能做刷单', []),
                  logger=Mock(), time=time, json=json, _html=html, InlineKeyboardMarkup=Keyboard,
                  InlineKeyboardButton=lambda text, **kw: NS(text=text, **kw))
        load(ns, 'submit_message_for_analysis', 'build_submission_metadata')
        command = NS(from_user=NS(id=5153827615), delete=AsyncMock())
        target = NS(from_user=NS(id=9120526343, full_name='广告号'), message_id=200136,
                    text='手机就能做刷单', caption=None, delete=AsyncMock())
        chat = NS(id=-1002678342338, title='海湖庄园')
        bot = NS(forward_message=AsyncMock(return_value=NS(message_id=9001)),
                 send_message=AsyncMock(return_value=NS(message_id=9002)))
        await ns['submit_message_for_analysis'](bot, command, target, chat)
        command.delete.assert_awaited_once()
        target.delete.assert_not_awaited()
        bot.forward_message.assert_awaited_once()
        self.assertEqual(bot.forward_message.call_args.kwargs['chat_id'], '@sink')
        self.assertEqual(bot.forward_message.call_args.kwargs['from_chat_id'], -1002678342338)
        self.assertEqual(bot.forward_message.call_args.kwargs['message_id'], 200136)
        self.assertEqual(bot.send_message.await_count, 2)
        first = bot.send_message.call_args_list[0]
        self.assertEqual(first.args[0], '@sink')
        self.assertEqual(first.kwargs['reply_to_message_id'], 9001)
        for expected in ('提交分析', '广告违规', '文字 / 附说明文字', '刷单', 'trace123'):
            self.assertIn(expected, first.args[1])
        self.assertIn('不自动处罚', first.args[1])
        second = bot.send_message.call_args_list[1]
        self.assertEqual(second.args[0], '@sink')
        self.assertEqual(second.kwargs['reply_to_message_id'], 9002)
        meta = second.args[1]
        for expected in ('机读信息', '被转发者 ID', '<code>9120526343</code>',
                         '<code>-1002678342338</code>', 'manual_submit', '刷单'):
            self.assertIn(expected, meta)

    async def test_at_analyze_ignores_non_superadmin(self):
        ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  config={'admin_tg_id': 5153827615}, logger=Mock(), time=time, _html=html,
                  check_specific_message=AsyncMock())
        load(ns, 'submit_message_for_analysis')
        command = NS(from_user=NS(id=123), delete=AsyncMock())
        bot = NS(forward_message=AsyncMock(), send_message=AsyncMock())
        await ns['submit_message_for_analysis'](bot, command, NS(message_id=1), NS(id=-1))
        command.delete.assert_not_awaited()
        ns['check_specific_message'].assert_not_awaited()
        bot.forward_message.assert_not_awaited()

    def test_at_analyze_is_superadmin_only_in_handler(self):
        src = ast.unparse(next(n for n in TREE.body
                              if isinstance(n, ast.AsyncFunctionDef) and n.name == 'tg_message_handler'))
        self.assertIn('user.id == config.get(\'admin_tg_id\', 0)', src)
        self.assertIn("text_stripped == '@分析'", src)
        self.assertIn('submit_message_for_analysis', src)

    async def test_at_analyze_without_reply_deletes_command_and_prompts(self):
        ns = dict(config={'admin_tg_id': 5153827615, 'log_channel': '@sink'},
                  Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  get_linked_chat_id=AsyncMock(return_value=0),
                  logger=Mock(), fmt_chat=lambda c: 'fixture', time=time,
                  extract_full_message_text=lambda m: (m.text or '', []),
                  rich_message_data=lambda m: {}, rich_message_block_count=lambda m: 0,
                  review_diagnostics=NS(message_type=lambda m: '文字'),
                  record_user_group_activity=Mock(), is_manager=AsyncMock(return_value=True),
                  group_control=NS(active=AsyncMock(return_value=True)),
                  spawn=lambda coro: coro.close(), delete_later=AsyncMock(),
                  submit_message_for_analysis=AsyncMock())
        load(ns, 'tg_message_handler')
        user = NS(id=5153827615, username='admin', full_name='Admin', is_bot=False)
        chat = NS(id=-1001, type='supergroup', title='fixture', username=None,
                  send_message=AsyncMock(return_value=NS(message_id=2)))
        msg = NS(from_user=user, chat=chat, text='@分析', caption=None, sender_chat=None,
                 reply_to_message=None, message_id=9, delete=AsyncMock())
        try:
            await ns['tg_message_handler'](NS(message=msg, edited_message=None), NS(bot=NS()))
        except Exception:
            pass
        msg.delete.assert_awaited_once()
        ns['submit_message_for_analysis'].assert_not_awaited()
        self.assertTrue(chat.send_message.called)
        self.assertIn('回复要分析', chat.send_message.call_args.args[0])

    async def test_at_analyze_only_when_group_moderation_enabled(self):
        ns = dict(config={'admin_tg_id': 5153827615, 'log_channel': '@sink'},
                  Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  get_linked_chat_id=AsyncMock(return_value=0),
                  logger=Mock(), fmt_chat=lambda c: 'fixture',
                  extract_full_message_text=lambda m: (m.text or '', []),
                  rich_message_data=lambda m: {}, rich_message_block_count=lambda m: 0,
                  review_diagnostics=NS(message_type=lambda m: '文字'),
                  record_user_group_activity=Mock(), is_manager=AsyncMock(return_value=True),
                  group_control=NS(active=AsyncMock(return_value=False)),
                  submit_message_for_analysis=AsyncMock(),
                  spawn=lambda coro: coro.close(), delete_later=AsyncMock())
        load(ns, 'tg_message_handler')
        user = NS(id=5153827615, username='admin', full_name='Admin', is_bot=False)
        chat = NS(id=-1001, type='supergroup', title='fixture', username=None,
                  send_message=AsyncMock(return_value=NS(message_id=2)))
        msg = NS(from_user=user, chat=chat, text='@分析', caption=None, sender_chat=None,
                 reply_to_message=NS(from_user=NS(id=42), message_id=5), message_id=9,
                 delete=AsyncMock())
        update = NS(message=msg, edited_message=None)
        try:
            await ns['tg_message_handler'](update, NS(bot=NS()))
        except Exception:
            pass
        ns['submit_message_for_analysis'].assert_not_awaited()
        self.assertFalse(msg.delete.called)

    def test_chat_engine_and_agent_tools_are_removed(self):
        names={n.name for n in TREE.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))}
        self.assertFalse({'handle_ai_bot_conversation','ai_chat_completion','read_server_file_content'} & names)
        self.assertNotIn('GUARD_AGENT_TOOLS',SOURCE)


class AdminResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_endpoint_does_not_report_telegram_ready_when_only_web_is_alive(self):
        ns=dict(bot_app=None,web=NS(json_response=lambda body,**kw:NS(body=body,**kw)))
        load(ns,'handle_health')
        result=await ns['handle_health'](None)
        self.assertEqual(result.status,503)
        self.assertFalse(result.body['ok'])
        ns['bot_app']=NS(running=True,updater=NS(running=True))
        result=await ns['handle_health'](None)
        self.assertEqual(result.status,200)
        self.assertTrue(result.body['telegram'])

    async def test_restart_cleans_previous_daily_cleanup_and_watchdog_tasks(self):
        task=asyncio.create_task(asyncio.Event().wait())
        app=NS(updater=NS(stop=AsyncMock()),stop=AsyncMock(),shutdown=AsyncMock())
        ns=dict(asyncio=asyncio,telegram_bg_tasks={task},bot_app=app,timers={},logger=Mock(),
                notice_cleanup=NS(close=AsyncMock()))
        load(ns,'_stop_telegram_bot_locked')
        await ns['_stop_telegram_bot_locked']()
        self.assertTrue(task.cancelled())
        self.assertFalse(ns['telegram_bg_tasks'])
        self.assertIsNone(ns['bot_app'])
        ns['notice_cleanup'].close.assert_awaited_once()

    def ns(self):
        return dict(config={'trusted':[]},ROOT=Path('/not-real'),time=time,json=json,asyncio=asyncio,
                    purge_ban_records=Mock(return_value=(True,True)),
                     fast_track=NS(remove=Mock()),FAST_TRACK={},RECENTLY_UNBANNED={},
                     UNBAN_CHALLENGES={}, record_action_receipt=AsyncMock(),
                     UNBAN_SUPPRESS_SECONDS=180,pending={},timers={},save_state=Mock(),
                    group_control=NS(states={'-1':{},'-2':{}}), moderation_lock=lambda *args:asyncio.Lock(),
                    unban_and_restore_user=AsyncMock(return_value=False),record_audit=AsyncMock(),
                    settings=NS(save=Mock(),root=Path('/not-real')),atomic_write=Mock(),logger=Mock())

    async def test_failed_groups_are_not_counted_and_local_state_is_not_committed(self):
        ns=self.ns();load(ns,'unban_user_everywhere')
        self.assertEqual(await ns['unban_user_everywhere'](object(),42),0)
        self.assertNotIn(42,ns['config']['trusted'])
        ns['purge_ban_records'].assert_not_called()
        receipt = ns['record_audit'].call_args.kwargs['action_receipt']
        self.assertEqual((int(receipt), receipt.as_dict()['total']), (0, 2))
        self.assertFalse(any(row['status'] == 'confirmed' for row in receipt.rows))
        self.assertEqual(ns['record_audit'].call_args.args[2], '解封未确认')

    async def test_partial_group_success(self):
        ns=self.ns();load(ns,'unban_user_everywhere')
        ns['unban_and_restore_user'].side_effect=[True,False]
        self.assertEqual(await ns['unban_user_everywhere'](object(),42),1)
        self.assertEqual(ns['record_audit'].call_args.args[2], '部分解封')
        self.assertNotIn(42,ns['config']['trusted'])
        ns['purge_ban_records'].assert_not_called()

    async def test_confirmed_unban_is_labeled_unbanned(self):
        ns=self.ns();load(ns,'unban_user_everywhere')
        ns['unban_and_restore_user'].return_value=True
        self.assertEqual(await ns['unban_user_everywhere'](object(),42),2)
        self.assertEqual(ns['record_audit'].call_args.args[2], '已解封')
        self.assertIn(42,ns['config']['trusted'])
        ns['purge_ban_records'].assert_called_once_with(42)

    async def test_no_target_does_not_claim_unbanned(self):
        ns=self.ns();load(ns,'unban_user_everywhere')
        ns['group_control'].states={}
        self.assertEqual(await ns['unban_user_everywhere'](object(),42),0)
        self.assertEqual(ns['record_audit'].call_args.args[2], '解封未确认')

    async def test_web_unban_runs_shared_helper_and_reports_partial(self):
        ns=dict(is_authed=lambda req:True,
                web=NS(json_response=lambda body,**kwargs:NS(body=body,**kwargs)),
                bot_app=NS(running=True,bot=object()),group_control=NS(states={'-1':{},'-2':{}}),
                unban_user_everywhere=AsyncMock(return_value=0),logger=Mock())
        load(ns,'handle_blacklist_remove')
        response=await ns['handle_blacklist_remove'](NS(post=AsyncMock(return_value={'user_id':'42'})))
        self.assertFalse(response.body['ok'])
        ns['unban_user_everywhere'].assert_awaited_once()

    async def test_web_ban_runs_shared_helper_instead_of_only_writing_database(self):
        ns=dict(is_authed=lambda req:True,
                web=NS(json_response=lambda body,**kwargs:NS(body=body,**kwargs)),
                bot_app=NS(running=True,bot=object()),group_control=NS(states={'-1':{}}),
                blacklist_user=AsyncMock(return_value=1),USER_INFO_CACHE={},logger=Mock(),
                config={'admin_tg_id':7},
                _user_stub=lambda uid: NS(id=uid, username='', full_name='后台管理员'))
        load(ns,'handle_blacklist_add')
        response=await ns['handle_blacklist_add'](NS(post=AsyncMock(return_value={'user_id':'42'})))
        self.assertTrue(response.body['ok'])
        ns['blacklist_user'].assert_awaited_once()
        self.assertEqual(ns['blacklist_user'].call_args.kwargs['operator'].id, 7)

    async def test_web_actions_do_not_mutate_records_when_telegram_not_ready(self):
        ns=dict(is_authed=lambda req:True,bot_app=None,
                web=NS(json_response=lambda body,**kwargs:NS(body=body,**kwargs)),
                unban_user_everywhere=AsyncMock(),blacklist_user=AsyncMock(),logger=Mock())
        load(ns,'handle_blacklist_add','handle_blacklist_remove')
        for name in ('handle_blacklist_add','handle_blacklist_remove'):
            result=await ns[name](NS(post=AsyncMock(return_value={'user_id':'42'})))
            self.assertEqual(result.status,503)
        ns['unban_user_everywhere'].assert_not_awaited()
        ns['blacklist_user'].assert_not_awaited()

    async def test_failed_unban_or_restore_api_cannot_report_success(self):
        ns=dict(ChatPermissions=NS(all_permissions=lambda:object()),logger=Mock())
        load(ns,'unban_and_restore_user')
        bot=NS(unban_chat_member=AsyncMock(return_value=False))
        self.assertFalse(await ns['unban_and_restore_user'](bot,-1,42))
        bot.unban_chat_member.return_value=True
        bot.get_chat_member=AsyncMock(return_value=NS(status='kicked'))
        self.assertFalse(await ns['unban_and_restore_user'](bot,-1,42))


class LearningAndFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_rendered_admin_page_does_not_let_blacklist_text_close_script(self):
        hostile='</script><script>INERT_TEST</script>'
        values={}
        for node in TREE.body:
            if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('INDEX_HTML','PAGE_CSS') for t in node.targets):
                values[node.targets[0].id]=ast.literal_eval(node.value)
        ns=dict(is_authed=lambda req:True,esc=html.escape,config={'ad_rules':{'text':[],'compact':[],'buttons':[]}},
                BANNED_USERS={'42':{'full_name':hostile}},GOD_BANNED_USERS={},
                group_control=NS(states={}),CHAT_TITLES={},CHAT_USERNAMES={},
                json=json,clean_surrogates=lambda v:v,public_provider=lambda p:p,ALL_SUPPORTED_MODELS=[],
                format_duration=str,render_policy_editors=lambda p:'',format_rule_lines=lambda r:'',
                DEFAULT_RULES={'text':[],'compact':[],'buttons':[]},hint=lambda s:'configured',
                learning_log=NS(get_state=lambda root:{'promote_after':2}),ROOT=Path('/not-real'),
                FAST_TRACK={},EMOJI_STATUS_BLOCK={},client_profiles=NS(load=lambda:{'profile':'none'}),
                bot_app=None,web=NS(Response=lambda **kwargs:NS(**kwargs)),**values)
        load(ns,'handle_index')
        result=await ns['handle_index'](NS(query={}))
        self.assertNotIn(hostile,result.text)
        self.assertIn(r'\u003c/script>',result.text)

    def test_toast_treats_hostile_response_as_text_in_javascript(self):
        tree_value=next(ast.literal_eval(n.value) for n in TREE.body if isinstance(n,ast.Assign)
                        and any(isinstance(t,ast.Name) and t.id=='INDEX_HTML' for t in n.targets))
        fn=re.search(r'function showToast\(.*?\n}',tree_value,re.S).group()
        js="""
let rendered;
const document={createElement:()=>({style:{},set innerHTML(v){throw Error('unsafe HTML sink');}}),
                body:{appendChild:x=>{rendered=x;}}};
const setTimeout=()=>{};
""" + fn + "\nshowToast('<img src=x onerror=INERT>'); if (!rendered.textContent.includes('<img')) process.exit(1);"
        result=subprocess.run(['node','-'],input=js,text=True,capture_output=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)

    async def test_incomplete_alert_is_rate_limited_and_not_a_punishment(self):
        ns=dict(logger=Mock(),time=NS(monotonic=lambda:1000),INCOMPLETE_REVIEW_ALERTS={},
                notify_admin_error=AsyncMock(),_html=html)
        load(ns,'report_incomplete_review')
        bot = NS(send_message=AsyncMock())
        await ns['report_incomplete_review'](bot,-1,42,'synthetic')
        await ns['report_incomplete_review'](bot,-1,42,'synthetic')
        self.assertEqual(bot.send_message.await_count,1)

    async def test_profile_disabled_keeps_two_value_contract_and_unknown_status(self):
        uncertain=ContextVar('profile_unknown',default=False)
        ns=dict(config={'ad_policy':{'profile_prompt':''}},PROFILE_PROMPT='',review_uncertain=uncertain)
        load(ns,'evaluate_profile')
        self.assertEqual(await ns['evaluate_profile'](None,NS()),(False,''))
        self.assertTrue(uncertain.get())

    async def test_hallucinated_keyword_is_not_learned(self):
        ns=dict(explicit_solicitation=lambda t:'',check_fast_ad_patterns=lambda *a,**k:(False,''),
                local_hit=lambda t:'',TEXT_PROMPT='synthetic',squash=lambda t:t.strip(),
                ai_json=AsyncMock(return_value={'is_ad':True,'reason':'synthetic',
                    'evidence':'fixture current promotion','ad_keyword':'unrelated word'}),
                is_true=lambda x:x is True,valid_ad_evidence=lambda e,s:bool(e and e in s),
                auto_learn_phrase=Mock(),auto_learn_ad_keyword=Mock(),logger=Mock())
        load(ns,'evaluate_text')
        await ns['evaluate_text']('fixture current promotion')
        self.assertNotEqual(ns['auto_learn_phrase'].call_args.args[0],'unrelated word')

    async def test_restriction_failure_still_attempts_message_deletion(self):
        ns=dict(group_control=NS(active=AsyncMock(return_value=True)),pending={},time=time,
                MUTE_SECONDS=120,datetime=datetime,timezone=timezone,mute_permissions=lambda:{},
                logger=Mock(),delete_review_message=AsyncMock())
        load(ns,'_punish')
        bot=NS(restrict_chat_member=AsyncMock(side_effect=RuntimeError('synthetic failure')))
        msg=object()
        await ns['_punish'](msg,NS(id=42),NS(id=-1),'synthetic',NS(bot=bot))
        ns['delete_review_message'].assert_awaited_once_with(msg,-1,42)
        self.assertFalse(ns['pending'])

    def test_phrase_waits_for_configured_threshold(self):
        current={'phrases':[]}
        ns=dict(config=current,re=re,squash=lambda t:t.replace(' ',''),save_library=Mock(),
                learning_log=NS(record=Mock(return_value=({'hits':1},False)),
                                get_state=lambda root:{'promote_after':2}),ROOT=Path('/not-real'),logger=Mock())
        load(ns,'auto_learn_phrase')
        self.assertFalse(ns['auto_learn_phrase']('synthetic phrase'))
        self.assertEqual(current['phrases'],[])
        ns['learning_log'].record.return_value=({'hits':2},True)
        self.assertTrue(ns['auto_learn_phrase']('synthetic phrase'))
        self.assertEqual(len(current['phrases']),1)

    def test_output_redacts_entire_known_values_and_literal_patterns(self):
        ns=dict(config={'bot_token':'fictional-token','ai_api_key':'fake-key',
                        'ai_providers':[{'api_key':'fictional-backup'}]},re=re)
        load(ns,'redact_sensitive_output')
        result=ns['redact_sensitive_output']('fictional-token fictional-backup\nPASSWORD=fake-value\n')
        for value in ('fictional-token','fictional-backup','fake-value'):
            self.assertNotIn(value,result)

    def test_script_json_and_dynamic_results_use_safe_sinks(self):
        index=next(n for n in TREE.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='handle_index')
        code=ast.unparse(index)
        self.assertIn("replace('<', '\\\\u003c')",code)
        self.assertIn('t.textContent =',SOURCE)
        self.assertIn('resSpan.textContent =',SOURCE)
        self.assertIn('function downloadLogs()',SOURCE)


if __name__ == '__main__':
    unittest.main()
