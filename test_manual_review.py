"""Manual review behavior with mock Telegram/model; no real data or requests."""
import ast
import asyncio
import html
import json
import unittest
from contextvars import ContextVar
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
import notification_format as fmt

TREE = ast.parse(Path(__file__).with_name('app.py').read_text())


def fixture():
    names = {'check_specific_message', '_check_message_body', 'valid_ad_evidence',
             'remember_ai_receipt', 'ai_receipts_for', 'parse_json_loose'}
    ns = dict(asyncio=asyncio, json=json, re=__import__('re'), time=__import__('time'),
              kw_candidates=__import__('kw_candidates'),
              extract_full_message_text=lambda m: (m.text, []), message_review_context=lambda m: '',
              rich_message_data=lambda m: {}, rich_message_block_count=lambda m: 0,
              rich_commercial_structure_hint=lambda *a, **kw: '',
              match_any_rule_library=lambda **kw: '',
              check_fast_ad_patterns=lambda *a, **kw: (False, ''),
              quoted_promotion_abuse=lambda *a: '',
              squash=lambda s: ''.join(str(s).split()), TEXT_PROMPT='fixture', logger=Mock(),
              review_uncertain=ContextVar('uncertain', default=False),
              AI_RECEIPT=ContextVar('receipt', default=None), AI_RECEIPTS_BY_TRACE={},
              observability=NS(current_id=lambda: 'fixture_trace'),
              ai_json=AsyncMock(return_value=dict(is_ad=False, reason='普通发言',
                  message_is_ad=False, message_reason='普通数字', message_evidence='',
                  profile_is_ad=False, profile_reason='正常资料', profile_evidence='',
                  combined_is_ad=False, current_evidence='', context_evidence='')))
    nodes = [n for n in TREE.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<manual>', 'exec'), ns)
    msg = NS(text='7', from_user=NS(id=42, full_name='普通昵称', username='fixture_user'),
             message_id=51, entities=[], caption_entities=[])
    bot = NS(get_chat=AsyncMock(return_value=NS(id=42, bio='个人兴趣介绍')))
    return ns, msg, bot


class ManualReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_digit_still_sends_name_bio_and_reports_separate_results(self):
        ns, msg, bot = fixture()
        result = await ns['check_specific_message'](msg, bot)
        args = ns['ai_json'].call_args
        payload = json.loads(args.args[1])
        self.assertEqual(payload['current_message'], '7')
        self.assertEqual(payload['nickname'], '普通昵称')
        self.assertEqual(payload['bio'], '个人兴趣介绍')
        self.assertEqual(payload['bio_status'], '已读取')
        self.assertTrue(result['checked'])
        self.assertFalse(result['is_ad'])
        self.assertIn('正文不足', result['text_result'])
        self.assertEqual(result['profile_result'], '未发现广告')

    async def test_failed_bio_is_unknown_and_not_claimed_clear(self):
        ns, msg, bot = fixture()
        bot.get_chat.side_effect = RuntimeError('fixture')
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['checked'])
        self.assertFalse(result['is_ad'])
        self.assertEqual(result['bio_status'], '读取失败')
        self.assertIn('简介未完成', result['profile_result'])
        self.assertEqual(json.loads(ns['ai_json'].call_args.args[1])['bio_status'], '读取失败')

    async def test_profile_ad_is_distinct_from_digit_message(self):
        ns, msg, bot = fixture()
        bot.get_chat.return_value.bio = '接单批发服务 联系客服'
        ns['ai_json'].return_value.update(is_ad=True, reason='简介主动招揽',
            profile_is_ad=True, profile_reason='公开接单批发', profile_evidence='接单批发服务')
        result = await ns['check_specific_message'](msg, bot)
        self.assertTrue(result['is_ad'])
        self.assertFalse(result['message_ad'])
        self.assertTrue(result['profile_ad'])
        self.assertEqual(result['profile_result'], '广告')
        self.assertIn('正文不足', result['text_result'])
        self.assertIn('简介违规', result['reasons'][0])
        self.assertEqual(result['violation_sources'], ['bio'])
        self.assertEqual(result['profile_evidence'], '简介：接单批发服务')

    async def test_hallucinated_profile_evidence_does_not_punish(self):
        ns, msg, bot = fixture()
        ns['ai_json'].return_value.update(is_ad=True, reason='虚构', profile_is_ad=True,
                                          profile_evidence='不存在的推广服务')
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['checked'])
        self.assertFalse(result['is_ad'])
        self.assertEqual(result['profile_result'], '证据不符')

    async def test_contact_only_bio_link_is_not_profile_evidence(self):
        ns, msg, bot = fixture()
        bio = '请务必通过专属机器人留言 t.me/Ruin_robot'
        bot.get_chat.return_value.bio = bio
        ns['ai_json'].return_value.update(is_ad=True, reason='简介提供频道链接',
            profile_is_ad=True, bio_is_ad=True, bio_reason='引流',
            profile_evidence=bio, bio_evidence=bio)
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['is_ad'])
        self.assertFalse(result['profile_ad'])
        # 整段只有联系方式属于确定性结论：不留在「需人工复核」，直接算检查完成。
        self.assertFalse(result['needs_review'])
        self.assertTrue(result['checked'])
        self.assertEqual(result['profile_result'], '未发现广告')
        self.assertEqual(result['bio_result'], '仅联系方式')
        self.assertTrue(result['ai_receipts']['manual_check']['rejected'])
        card = fmt.check_result(result)
        self.assertIn('结论：未发现广告', card)
        self.assertIn('广告：是（未采纳）', card)
        self.assertIn('昵称/简介整段只有联系方式', card)

    async def test_contact_only_bio_with_solicitation_still_violates(self):
        ns, msg, bot = fixture()
        bio = '加频道领福利 t.me/abc'
        bot.get_chat.return_value.bio = bio
        ns['ai_json'].return_value.update(is_ad=True, reason='招揽',
            profile_is_ad=True, bio_is_ad=True, profile_evidence=bio, bio_evidence=bio)
        result = await ns['check_specific_message'](msg, bot)
        self.assertTrue(result['profile_ad'])
        self.assertTrue(result['is_ad'])
        self.assertEqual(result['violation_sources'], ['bio'])

    async def test_one_digit_cannot_be_combined_ad_evidence(self):
        ns, msg, bot = fixture()
        bot.get_chat.return_value.bio = '接单批发服务'
        ns['ai_json'].return_value.update(is_ad=True, reason='联合', combined_is_ad=True,
            current_evidence='7', context_evidence='接单批发服务')
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['is_ad'])
        self.assertFalse(result['checked'])

    async def test_missing_schema_is_incomplete_with_receipt_retained(self):
        ns, msg, bot = fixture()
        ns['ai_json'].return_value = dict(is_ad=True, reason='返回缺字段')
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['checked'])
        self.assertIn('格式不完整', result['source'])
        self.assertEqual(result['ai_receipts']['manual_check']['reason'], '返回缺字段')

    async def test_local_message_violation_survives_model_failure(self):
        ns, msg, bot = fixture()
        ns['match_any_rule_library'] = lambda **kw: 'fixture_rule'
        ns['ai_json'].return_value = None
        result = await ns['check_specific_message'](msg, bot)
        self.assertTrue(result['checked'])
        self.assertTrue(result['is_ad'])
        self.assertIn('本地规则', result['text_result'])

    async def test_long_message_is_not_reported_as_fully_checked(self):
        ns, msg, bot = fixture()
        msg.text = '普通聊天' * 500
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['checked'])
        self.assertFalse(result['is_ad'])
        self.assertIn('部分正文', result['text_result'])
        self.assertIn('长度限制', result['scope_note'])
        self.assertEqual(len(json.loads(ns['ai_json'].call_args.args[1])['current_message']), 1500)

    async def test_long_profile_is_not_reported_as_fully_checked(self):
        ns, msg, bot = fixture()
        bot.get_chat.return_value.bio = '普通介绍' * 500
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['checked'])
        self.assertIn('部分资料', result['profile_result'])

    async def test_excess_buttons_are_not_reported_as_fully_checked(self):
        ns, msg, bot = fixture()
        ns['extract_full_message_text'] = lambda m: (m.text, ['示例按钮'] * 13)
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['checked'])
        self.assertIn('部分正文/按钮', result['text_result'])

    async def test_bot_receipt_with_wrong_identity_is_not_used(self):
        ns, msg, bot = fixture()
        bot.get_chat.return_value.id = 43
        result = await ns['check_specific_message'](msg, bot)
        self.assertEqual(result['bio_status'], '读取失败')
        self.assertEqual(json.loads(ns['ai_json'].call_args.args[1])['bio'], '')
        self.assertFalse(result['checked'])

    async def test_channel_author_keeps_existing_message_review(self):
        ns, msg, bot = fixture()
        msg.sender_chat = NS(id=-1002)
        ns['_check_message_body'] = AsyncMock(return_value=dict(
            checked=True, is_ad=False, reasons=[], evidence='普通频道正文', source='AI 语义审核'))
        result = await ns['check_specific_message'](msg, bot)
        self.assertTrue(result['checked'])
        self.assertFalse(result['is_ad'])
        self.assertIn('不适用', result['profile_result'])
        self.assertEqual(ns['_check_message_body'].call_args.args, (msg,))
        self.assertEqual(ns['_check_message_body'].call_args.kwargs, {'learn': False})
        bot.get_chat.assert_not_awaited()


class ManualEntryPointTests(unittest.IsolatedAsyncioTestCase):
    def _look_ns(self, result, events=None):
        ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object), _html=html,
                  config={'admin_tg_id': 99}, BANNED_USERS={},
                  is_manager=AsyncMock(return_value=True),
                  observability=NS(emit=events or Mock()),
                  query_user_risk_profile=AsyncMock(return_value=('<b>用户记录</b>', object())),
                  look_look_keyboard=Mock(return_value='MEMBER_KB'),
                  check_specific_message=AsyncMock(return_value=result),
                  blacklist_user=AsyncMock(return_value=1), record_audit=AsyncMock(),
                  reply_action_receipt=AsyncMock(),
                  admin_cmd_reply=AsyncMock())
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == 'cmd_check_user')
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<look-handler>', 'exec'), ns)
        return ns

    async def test_look_local_library_hit_bans_and_deletes(self):
        result = dict(checked=True, is_ad=True, local_ad=True, profile_ad=False,
                      text_result='广告（本地规则）', profile_result='未发现广告',
                      reasons=['命中正式词库：测试'], evidence='测试正文')
        ns = self._look_ns(result)
        target = NS(from_user=NS(id=42), delete=AsyncMock())
        command = NS(reply_to_message=target)
        bot = object()
        await ns['cmd_check_user'](
            NS(effective_message=command, effective_user=NS(id=99),
               effective_chat=NS(id=-1001, type='supergroup', title='测试群')),
            NS(args=[], bot=bot))
        ns['check_specific_message'].assert_awaited_once_with(target, bot, learn=True)
        target.delete.assert_awaited_once()
        ns['blacklist_user'].assert_awaited_once()
        ns['record_audit'].assert_awaited_once()
        self.assertIn('广告违规', ns['admin_cmd_reply'].call_args.args[1])
        ns['reply_action_receipt'].assert_awaited_once_with(command, 1)

    async def test_look_ai_only_verdict_goes_to_sediment_without_punishment(self):
        result = dict(checked=True, is_ad=True, local_ad=False,
                      text_result='广告', profile_result='未发现广告',
                      reasons=['AI 判定'], evidence='测试正文')
        ns = self._look_ns(result)
        target = NS(from_user=NS(id=42), delete=AsyncMock())
        command = NS(reply_to_message=target)
        await ns['cmd_check_user'](
            NS(effective_message=command, effective_user=NS(id=99),
               effective_chat=NS(id=-1001, type='supergroup', title='测试群')),
            NS(args=[], bot=object()))
        target.delete.assert_not_awaited()
        ns['blacklist_user'].assert_not_awaited()
        ns['record_audit'].assert_not_awaited()
        ns['reply_action_receipt'].assert_not_awaited()
        card = ns['admin_cmd_reply'].call_args.args[1]
        self.assertIn('自动沉淀池', card)
        self.assertIn('未自动处罚', card)

    async def test_look_clean_message_is_not_punished(self):
        result = dict(checked=True, is_ad=False, local_ad=False,
                      text_result='未发现广告', profile_result='未发现广告',
                      reasons=[], evidence='普通正文')
        ns = self._look_ns(result)
        target = NS(from_user=NS(id=42), delete=AsyncMock())
        await ns['cmd_check_user'](
            NS(effective_message=NS(reply_to_message=target), effective_user=NS(id=99),
               effective_chat=NS(id=-1001, type='supergroup', title='测试群')),
            NS(args=[], bot=object()))
        ns['blacklist_user'].assert_not_awaited()
        self.assertIn('没有核实违规', ns['admin_cmd_reply'].call_args.args[1])

    async def test_look_id_argument_does_not_leak_target_into_events(self):
        events = Mock()
        ns = self._look_ns(dict(checked=False, is_ad=False), events=events)
        await ns['cmd_check_user'](
            NS(effective_message=NS(reply_to_message=None), effective_user=NS(id=99),
               effective_chat=NS(id=-1001, type='supergroup', title='测试群')),
            NS(args=['4242420001'], bot=object()))
        self.assertTrue(all('4242420001' not in repr(call) for call in events.call_args_list))
        ns['query_user_risk_profile'].assert_awaited_once()
        self.assertEqual(ns['query_user_risk_profile'].call_args.args[0], 4242420001)

    async def test_group_member_punished_like_manager_on_library_hit(self):
        result = dict(checked=True, is_ad=True, local_ad=True, profile_ad=False,
                      text_result='广告（本地规则）', profile_result='未发现广告',
                      reasons=['命中正式词库：测试'], evidence='测试正文')
        ns = self._look_ns(result)
        ns['is_manager'] = AsyncMock(return_value=False)
        target = NS(from_user=NS(id=42), delete=AsyncMock())
        await ns['cmd_check_user'](
            NS(effective_message=NS(reply_to_message=target), effective_user=NS(id=7),
               effective_chat=NS(id=-1001, type='supergroup', title='测试群')),
            NS(args=[], bot=object()))
        ns['blacklist_user'].assert_awaited_once()
        target.delete.assert_awaited_once()

    async def test_group_member_card_still_shows_four_buttons(self):
        ns = self._look_ns(dict(checked=False, is_ad=False))
        ns['is_manager'] = AsyncMock(return_value=False)
        await ns['cmd_check_user'](
            NS(effective_message=NS(reply_to_message=None), effective_user=NS(id=7),
               effective_chat=NS(id=-1001, type='supergroup', title='测试群')),
            NS(args=['4242420001'], bot=object()))
        self.assertEqual(ns['admin_cmd_reply'].call_args.kwargs['reply_markup'], 'MEMBER_KB')
        self.assertFalse(ns['query_user_risk_profile'].call_args.kwargs['requester_is_admin'])

    async def test_look_private_non_admin_only_sees_self_without_buttons(self):
        ns = self._look_ns(dict(checked=False, is_ad=False))
        await ns['cmd_check_user'](
            NS(effective_message=NS(reply_to_message=None), effective_user=NS(id=7),
               effective_chat=NS(id=7, type='private')),
            NS(args=['4242420001'], bot=object()))
        ns['query_user_risk_profile'].assert_awaited_once()
        self.assertEqual(ns['query_user_risk_profile'].call_args.args[0], 7)
        self.assertFalse(ns['query_user_risk_profile'].call_args.kwargs['requester_is_admin'])

    async def test_look_reply_delivery_records_success_and_failure_without_content(self):
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == 'admin_cmd_reply')
        for failure in (False, True):
            with self.subTest(failure=failure):
                emit = Mock()
                send = AsyncMock(side_effect=RuntimeError('private reply body')) if failure else AsyncMock(return_value=NS())
                msg = NS(chat=NS(send_message=send), delete=AsyncMock())
                ns = dict(observability=NS(emit=emit), spawn=Mock(),
                          delete_later=Mock(), notice_cleanup=NS(is_record_chat=Mock(return_value=False)),
                          NOTICE_TTL=60)
                exec(compile(ast.Module(body=[node], type_ignores=[]), '<admin-reply>', 'exec'), ns)
                if failure:
                    with self.assertRaisesRegex(RuntimeError, 'private reply body'):
                        await ns['admin_cmd_reply'](msg, 'private text', diagnostic_stage='look_look_reply')
                    emit.assert_called_once_with('delivery', 'look_look_reply', 'failed',
                                                 error_type='RuntimeError')
                else:
                    await ns['admin_cmd_reply'](msg, 'private text', diagnostic_stage='look_look_reply')
                    emit.assert_called_once_with('delivery', 'look_look_reply', 'sent')

    async def test_look_action_receipt_records_each_delivery_result_without_content(self):
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == 'reply_action_receipt')
        for failure in (False, True):
            with self.subTest(failure=failure):
                emit = Mock()
                send = AsyncMock(side_effect=RuntimeError('private receipt body')) if failure else AsyncMock()
                message = NS(chat=NS(send_message=send), reply_text=AsyncMock())
                ns = dict(observability=NS(emit=emit), logger=Mock())
                exec(compile(ast.Module(body=[node], type_ignores=[]), '<action-receipt>', 'exec'), ns)
                with patch('notification_format.action_result', return_value=['private receipt body']):
                    await ns['reply_action_receipt'](message, object(),
                                                      diagnostic_stage='look_look_action_receipt')
                status = 'failed' if failure else 'sent'
                emit.assert_called_once_with('delivery', 'look_look_action_receipt', status,
                                             **({'error_type': 'RuntimeError'} if failure else {}))
                self.assertNotIn('private receipt body', repr(emit.call_args))

    async def test_review_callback_reports_profile_ad_and_keeps_buttons(self):
        ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object),
                  time=__import__('time'), logger=Mock(), is_source_manager=AsyncMock(return_value=True),
                  _html=html, asyncio=asyncio, USER_INFO_CACHE={},
                  _display_identity=lambda uid, username='', full_name='': (
                      full_name or f'用户{uid}', f'@{username}' if username else '无用户名'),
                  user_profile_link=lambda uid, username='', name='': (
                      f"<a href='https://t.me/{username or uid}'>{name or uid}</a>"),
                  _is_placeholder_name=lambda name: False,
                  resolve_target_identity=AsyncMock(return_value=('Fixture', '@fixture')),
                  INCOMPLETE_REVIEW_MESSAGES={'fixture_trace': (object(), 42, -1001, __import__('time').time())},
                  blacklist_user=AsyncMock(), whitelist_user=AsyncMock(),
                  check_specific_message=AsyncMock(return_value=dict(
                      checked=True, is_ad=False, profile_ad=True, text_result='正文不足，未单独定性',
                      profile_result='广告', ai_receipts={'manual_check': dict(is_ad=True, reason='资料主动招揽')})))
        node = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
                    and n.name == 'incomplete_review_callback')
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<review-callback>', 'exec'), ns)
        markup = object()
        query = NS(data='irv_review:fixture_trace', message=NS(reply_markup=markup),
                   answer=AsyncMock(), edit_message_text=AsyncMock())
        await ns['incomplete_review_callback'](
            NS(callback_query=query, effective_user=NS(id=99), effective_chat=NS(id=-1001)), NS(bot=object()))
        card = query.edit_message_text.call_args
        self.assertIn('广告违规', card.args[0])
        self.assertIn('旧记录未区分', card.args[0])
        self.assertIn('广告：是', card.args[0])
        self.assertNotIn('未发现违规', card.args[0])
        self.assertIs(card.kwargs['reply_markup'], markup)
        self.assertEqual(card.kwargs['parse_mode'], 'HTML')
        ns['blacklist_user'].assert_not_awaited()
        ns['whitelist_user'].assert_not_awaited()
        ns['check_specific_message'].assert_awaited_once_with(
            ns['INCOMPLETE_REVIEW_MESSAGES']['fixture_trace'][0], unittest.mock.ANY, learn=False)


class FormatTests(unittest.TestCase):
    def test_receipt_filters_fields_and_escapes_and_collapses(self):
        value = fmt.receipt({'text': json.dumps(dict(is_ad=True, reason='<原因>&',
                          evidence='SECRET_EXTRA_FIELD', score=99))})
        self.assertIn('<blockquote expandable>', value)
        self.assertIn('广告：是', value)
        self.assertNotIn('是否广告', value)
        self.assertIn('原因：&lt;原因&gt;&amp;', value)
        self.assertNotIn('SECRET_EXTRA_FIELD', value)
        self.assertNotIn('score', value)
        self.assertNotIn('is_ad', value)

    def test_malformed_receipt_is_not_echoed(self):
        value = fmt.receipt({'text': 'raw malformed body <b>unsafe</b>'})
        self.assertIn('广告：未返回', value)
        self.assertNotIn('unsafe', value)

    def test_negative_receipt_uses_short_ad_label(self):
        value = fmt.receipt({'text': dict(is_ad=False, reason='正常发言')})
        self.assertIn('广告：否', value)
        self.assertNotIn('是否广告', value)

    def test_unaccepted_raw_ad_is_marked_against_final_verdict(self):
        card = fmt.check_result(dict(checked=False, needs_review=True, bio_status='已读取',
                                     bio_result='证据不符',
                                     ai_receipts={'manual_check': dict(is_ad=True, reason='简介含频道链接')}))
        self.assertIn('需人工复核', card)
        self.assertIn('广告：是', card)
        self.assertIn('未采纳、未处罚', card)

    def test_rejected_flag_marks_raw_ad_as_not_adopted(self):
        card = fmt.check_result(dict(checked=True, is_ad=False, bio_status='已读取',
                                     bio_result='仅联系方式',
                                     receipt_note='昵称/简介整段只有联系方式，该判定未采纳、未处罚',
                                     ai_receipts={'manual_check': dict(is_ad=True, rejected=True,
                                                                       reason='简介中提供频道链接')}))
        self.assertIn('结论：未发现广告', card)
        self.assertIn('广告：是（未采纳）', card)
        self.assertIn('昵称/简介整段只有联系方式', card)

    def test_accepted_ad_receipt_has_no_unaccepted_note(self):
        card = fmt.check_result(dict(checked=True, is_ad=True, profile_ad=True, bio_status='已读取',
                                     ai_receipts={'profile': dict(is_ad=True, reason='引流招揽')}))
        self.assertIn('广告违规', card)
        self.assertNotIn('未采纳、未处罚', card)

    def test_long_emoji_html_keeps_tags_balanced(self):
        value = fmt.fit_message(fmt.check_result(dict(checked=False, bio_status='读取失败',
            evidence='<&😀' * 1000, ai_receipts={'manual_check': dict(is_ad=False, reason='<&😀' * 900)})))
        self.assertEqual(value.count('<blockquote'), value.count('</blockquote>'))
        from html.parser import HTMLParser
        class Reader(HTMLParser):
            text = ''
            def handle_data(self, data): self.text += data
        reader = Reader(); reader.feed(value)
        self.assertLess(len(reader.text.encode('utf-16-le')) // 2, 3900)

    def test_fit_message_preserves_telegram_tags_under_limit(self):
        value = fmt.fit_message('<b>标题</b><blockquote expandable>' + ('😀' * 3000) + '</blockquote>')
        self.assertEqual(value.count('<blockquote expandable>'), 1)
        self.assertEqual(value.count('</blockquote>'), 1)
        from html.parser import HTMLParser
        class Reader(HTMLParser):
            text = ''
            def handle_data(self, data): self.text += data
        reader = Reader(); reader.feed(value)
        self.assertLessEqual(len(reader.text.encode('utf-16-le')) // 2, 3900)

    def test_full_completion_is_parsed_before_receipt_reduction(self):
        ns, _, _ = fixture()
        ns['remember_ai_receipt']('text', json.dumps(dict(evidence='x' * 2000,
                                                        is_ad=True, reason='末尾原因')))
        saved = ns['ai_receipts_for']('fixture_trace')['text']
        self.assertEqual(saved, dict(is_ad=True, reason='末尾原因'))
