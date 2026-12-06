"""Synthetic nickname/message regression tests, not a real-model quality eval."""
from contextvars import ContextVar
import json
import re
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock
import hashlib
from ad_rules import safe_search

from test_audit_repairs import handler_fixture, load


class NicknameReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ns = dict(re=re, time=time, json=json, TEXT_PROMPT='fixture review', ROUTER_PROMPT='fixture route',
                       squash=lambda text: re.sub(r'[\W_]+', '', text),
                       explicit_solicitation=lambda text: '', local_hit=lambda text: '',
                       check_fast_ad_patterns=lambda *args, **kwargs: (False, ''),
                       ai_json=AsyncMock(), is_true=lambda value: value is True,
                       auto_learn_phrase=Mock(), auto_learn_ad_keyword=Mock(),
                       auto_learn_profile_keyword=Mock(), logger=Mock(),
                       review_uncertain=ContextVar('nickname_uncertain', default=False),
                       PROFILE_IDENTITIES={}, needs_profile_context=lambda text: False,
                       normalize_cn=lambda text: re.sub(r'\s+', '', text), safe_search=safe_search,
                       evaluate_profile=AsyncMock(return_value=(False, '')),
                       bio_cache={}, PROFILE_TTL=300, observability=NS(emit=Mock()))
        load(self.ns, 'valid_ad_evidence', 'evaluate_text', 'has_high_risk_profile_context', 'profile_review_trigger', 'evaluate_message_context')
        self.body = '街边摄影任务，谁来参加？'
        self.name = '示例-*摄*影`任务`赚`积分'

    def answer(self, **extra):
        return dict(is_ad=True, reason='synthetic recruitment', evidence='谁来参加？',
                    needs_profile=False, uses_nickname=True,
                    nickname_evidence='摄*影`任务`赚', **extra)

    async def test_nickname_and_message_are_both_in_one_request(self):
        self.ns['ai_json'].return_value = dict(is_ad=False, reason='fixture', needs_profile=False,
                                               uses_nickname=False)
        route = {}
        await self.ns['evaluate_text'](self.body, nickname=self.name, routing=route)
        prompt, payload = self.ns['ai_json'].call_args.args
        self.assertIn(self.body, payload)
        self.assertIn(self.name, payload)
        self.assertIn('昵称', payload)
        self.assertIn('不能仅凭昵称', prompt)
        self.assertTrue(route['nickname_included'])
        self.assertFalse(route['needs_profile'])
        self.ns['ai_json'].assert_awaited_once()

    async def test_combination_can_be_ad_without_bio_but_does_not_learn_generic_question(self):
        self.ns['ai_json'].return_value = self.answer(ad_keyword='谁来参加')
        result = await self.ns['evaluate_text'](self.body, nickname=self.name, routing={})
        self.assertTrue(result[0])
        self.assertIsNone(result[2])
        self.ns['auto_learn_phrase'].assert_not_called()
        self.ns['auto_learn_ad_keyword'].assert_not_called()

    async def test_nickname_cannot_replace_current_message_evidence(self):
        data = self.answer();data['evidence'] = '摄*影`任务`赚'
        self.ns['ai_json'].return_value = data
        self.assertFalse((await self.ns['evaluate_text'](self.body, nickname=self.name))[0])
        self.assertTrue(self.ns['review_uncertain'].get())

    async def test_hallucinated_nickname_evidence_is_rejected(self):
        data = self.answer();data['nickname_evidence'] = '不存在的昵称原文'
        self.ns['ai_json'].return_value = data
        self.assertFalse((await self.ns['evaluate_text'](self.body, nickname=self.name))[0])
        self.assertTrue(self.ns['review_uncertain'].get())

    async def test_missing_nickname_evidence_is_rejected(self):
        data = self.answer();data.pop('nickname_evidence')
        self.ns['ai_json'].return_value = data
        self.assertFalse((await self.ns['evaluate_text'](self.body, nickname=self.name))[0])

    async def test_short_current_evidence_keeps_original_four_character_guard(self):
        data = self.answer();data['evidence'] = '参加'
        self.ns['ai_json'].return_value = data
        self.assertFalse((await self.ns['evaluate_text'](self.body, nickname=self.name))[0])

    async def test_short_nickname_evidence_is_rejected(self):
        data = self.answer();data['nickname_evidence'] = '拍'
        self.ns['ai_json'].return_value = data
        self.assertFalse((await self.ns['evaluate_text'](self.body, nickname=self.name))[0])

    async def test_missing_usage_flag_does_not_punish_or_learn(self):
        data = self.answer();data.pop('uses_nickname')
        self.ns['ai_json'].return_value = data
        self.assertFalse((await self.ns['evaluate_text'](self.body, nickname=self.name))[0])
        self.assertTrue(self.ns['review_uncertain'].get())
        self.ns['auto_learn_phrase'].assert_not_called()
        self.ns['auto_learn_ad_keyword'].assert_not_called()

    async def test_declared_nickname_use_without_nickname_is_rejected(self):
        self.ns['ai_json'].return_value = self.answer()
        self.assertFalse((await self.ns['evaluate_text'](self.body, nickname=''))[0])

    async def test_body_only_ad_keeps_existing_learning(self):
        self.ns['ai_json'].return_value = dict(is_ad=True, reason='fixture', evidence='招募刷单日结佣金',
                                               ad_keyword='刷单日结佣金', uses_nickname=False)
        result = await self.ns['evaluate_text']('招募刷单日结佣金，联系报名', nickname='普通群友')
        self.assertTrue(result[0])
        self.ns['auto_learn_phrase'].assert_called_once_with('刷单日结佣金')
        self.ns['auto_learn_ad_keyword'].assert_called_once_with('刷单日结佣金')

    async def test_legacy_call_without_nickname_preserves_contract(self):
        self.ns['ai_json'].return_value = dict(is_ad=True, reason='fixture', evidence='招募刷单日结佣金')
        result = await self.ns['evaluate_text']('招募刷单日结佣金')
        self.assertTrue(result[0])
        self.assertEqual(len(result), 3)

    async def test_normal_photo_discussion_is_not_punished(self):
        self.ns['ai_json'].return_value = dict(is_ad=False, reason='synthetic normal discussion',
                                               uses_nickname=False, needs_profile=False)
        result = await self.ns['evaluate_text']('分享今天拍的风景照片', nickname='随手拍爱好者', routing={})
        self.assertFalse(result[0])
        self.assertFalse(self.ns['review_uncertain'].get())
        self.ns['auto_learn_ad_keyword'].assert_not_called()

    async def test_anti_fraud_reply_context_is_not_current_sender_evidence(self):
        self.ns['ai_json'].return_value = dict(is_ad=False, reason='synthetic warning',
                                               uses_nickname=False, needs_profile=False)
        result = await self.ns['evaluate_text']('这个拍照赚钱的消息是骗局吗？', nickname='普通群友',
                                               source_context='他人引用：拍照就能赚钱，私聊报名', routing={})
        self.assertFalse(result[0])

    async def test_final_profile_route_records_identity_override(self):
        user = NS(id=17, full_name='旧昵称', username='fixture')
        route = {'needs_profile': False}
        await self.ns['profile_review_trigger'](user, '普通聊天', chat_id=-1, routing=route)
        user.full_name = '新昵称'
        route = {'needs_profile': False}
        self.assertTrue(await self.ns['profile_review_trigger'](user, '普通聊天', chat_id=-1, routing=route))
        self.assertTrue(route['profile_required'])
        self.assertEqual(route['profile_trigger'], 'identity_change')

    async def test_profile_route_and_empty_bio_are_distinct(self):
        user = NS(id=17, full_name='普通群友', username='fixture')
        route = {'needs_profile': True}
        self.ns['bio_cache'][17] = ('', time.time())
        result = await self.ns['evaluate_message_context'](NS(), user, self.body, routing=route)
        self.assertEqual(result[2], 'no_bio')
        self.assertTrue(route['profile_required'])
        self.assertEqual(route['profile_trigger'], 'model_route')
        self.ns['ai_json'].assert_not_awaited()
        self.ns['evaluate_profile'].assert_awaited_once()

    async def test_risk_words_override_negative_model_route_without_deciding_ad(self):
        user = NS(id=17, full_name='普通群友', username='fixture')
        for word in ('兼职', '开工', '收益', '赚钱', '兼\u3000职'):
            route = {'needs_profile': False}
            self.assertTrue(await self.ns['profile_review_trigger'](user, word, routing=route))
            self.assertEqual(route['profile_trigger'], 'high_risk_text')
        self.ns['ai_json'].assert_not_awaited()

    async def test_text_failure_forces_independent_profile_review_despite_negative_route(self):
        user = NS(id=17, full_name='普通群友', username='fixture')
        self.ns['ai_json'].return_value = dict(is_ad=True, evidence='根本不存在的证据', needs_profile=False)
        route = {}
        self.assertFalse((await self.ns['evaluate_text']('今天天气不错', routing=route))[0])
        self.ns['bio_cache'][17] = ('', time.time())
        await self.ns['evaluate_message_context'](NS(), user, '今天天气不错', routing=route)
        self.ns['evaluate_profile'].assert_awaited_once()
        self.assertEqual(route['profile_trigger'], 'text_review_incomplete')

    async def test_read_failure_still_checks_nickname_and_does_not_use_stale_bio(self):
        user = NS(id=17, full_name='示例兼职招募', username='fixture')
        self.ns['bio_cache'][17] = ('过期简介', time.time() - 10000)
        route = {'needs_profile': False, 'initial_profile_read_state': 'failed'}
        result = await self.ns['evaluate_message_context'](NS(), user, '兼职', routing=route)
        self.assertEqual(result, (False, '', 'unknown'))
        self.ns['evaluate_profile'].assert_awaited_once()
        self.assertEqual(route['profile_read_state'], 'failed')

    async def test_verified_profile_ad_is_a_violation_without_message_ad(self):
        user = NS(id=17, full_name='示例兼职招募', username='fixture')
        self.ns['evaluate_profile'].return_value = True, '昵称存在招募'
        self.ns['bio_cache'][17] = ('', time.time())
        route = {'needs_profile': False}
        result = await self.ns['evaluate_message_context'](NS(), user, '兼职', routing=route)
        self.assertEqual(result, (True, '昵称存在招募', 'ad'))
        self.assertFalse(self.ns['review_uncertain'].get())
        self.assertEqual(route['profile_state'], 'ad')

    async def test_recent_same_sender_context_is_sent_but_not_accepted_as_current_evidence(self):
        user = NS(id=17, full_name='群友', username='fixture')
        self.ns['bio_cache'][17] = ('欢迎联系报名课程', time.time())
        self.ns['ai_json'].return_value = dict(is_ad=True, evidence='联系报名课程', current_evidence='私聊报名')
        route = {'needs_profile': True}
        result = await self.ns['evaluate_message_context'](NS(), user, '今天拍照', routing=route,
                    history=[{'text': '私聊报名', 'ts': time.time()}, {'text': '已过期上下文', 'ts': 1}])
        payload = self.ns['ai_json'].call_args.args[1]
        self.assertIn('私聊报名', payload)
        self.assertNotIn('已过期上下文', payload)
        self.assertFalse(result[0])

    def test_evidence_whitespace_variants_only(self):
        match = self.ns['valid_ad_evidence']
        for evidence in ('兼职开工赚钱', '兼 职\n开工\t赚钱', '兼职\u00a0开工\u200b赚钱'):
            self.assertTrue(match(evidence, '兼\u3000职 开工\n赚钱'))
        for evidence in ('兼职赚钱开工', '兼职，开工赚钱', '兼职开工发财', '兼职'):
            self.assertFalse(match(evidence, '兼职 开工 赚钱'))

    async def test_real_independent_review_reads_name_when_bio_unavailable(self):
        self.ns.update(PROFILE_PROMPT='资料审核', profile_cache={}, hashlib=hashlib,
                       AI_STATS={'bio_ok': 0, 'bio_fail': 0})
        load(self.ns, 'evaluate_profile')
        self.ns['ai_json'].return_value = dict(is_ad=True, evidence='兼职报名私聊', reason='招募')
        route = {'profile_read_state': 'failed'}
        result = await self.ns['evaluate_profile'](NS(), NS(id=17, full_name='兼职报名私聊', username='fixture'), routing=route)
        self.assertTrue(result[0])
        self.assertTrue(route['nickname_checked'])
        self.assertFalse(route['bio_checked'])
        self.assertIn('读取失败', self.ns['ai_json'].call_args.args[1])
        self.ns['auto_learn_profile_keyword'].assert_called_once_with('name', '兼职报名私聊', '兼职报名私聊')
        self.assertEqual(route['violation_sources'], ['name'])

    async def test_real_independent_profile_rejects_fabricated_evidence(self):
        self.ns.update(PROFILE_PROMPT='资料审核', profile_cache={}, hashlib=hashlib,
                       AI_STATS={'bio_ok': 0, 'bio_fail': 0})
        load(self.ns, 'evaluate_profile')
        self.ns['bio_cache'][17] = ('正常兴趣介绍', time.time())
        self.ns['ai_json'].return_value = dict(is_ad=True, evidence='不存在的招募', reason='招募')
        route = {}
        result = await self.ns['evaluate_profile'](NS(), NS(id=17, full_name='普通群友', username='fixture'), routing=route)
        self.assertFalse(result[0])
        self.assertTrue(route['bio_checked'])
        self.ns['auto_learn_profile_keyword'].assert_not_called()


class HandlerRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_text_evidence_failure_does_not_skip_profile_or_punish(self):
        ns, msg, user, chat, update, ctx = handler_fixture(text='兼职开工')
        async def review(*args, **kwargs):
            ns['review_uncertain'].set(True)
            kwargs['routing'].update(needs_profile=False, nickname_included=True)
            return False, '', None
        ns['evaluate_text'].side_effect = review
        ns['evaluate_message_context'].return_value = False, '', 'unknown'
        await ns['tg_message_handler'](update, ctx)
        ns['evaluate_message_context'].assert_awaited_once()
        self.assertTrue(ns['evaluate_message_context'].call_args.kwargs['routing']['text_review_incomplete'])
        ns['punish'].assert_not_awaited()
        ns['report_incomplete_review'].assert_awaited_once()
        self.assertTrue(ns['report_incomplete_review'].call_args.kwargs['routing']['nickname_checked'])

    async def test_real_sender_name_is_passed_and_route_metadata_is_emitted(self):
        ns, msg, user, chat, update, ctx = handler_fixture(text='街边摄影任务，谁来参加？')
        user.full_name = '示例摄影任务赚积分'
        ns['observability'] = NS(mark_review=Mock(), emit=Mock())
        async def review(*args, **kwargs):
            kwargs['routing'].update(nickname_included=True, needs_profile=True, uses_nickname=False)
            return False, '', None
        ns['evaluate_text'].side_effect = review
        ns['evaluate_message_context'].return_value = (False, '', 'no_bio')
        await ns['tg_message_handler'](update, ctx)
        self.assertEqual(ns['evaluate_text'].call_args.kwargs['nickname'], user.full_name)
        events = [call for call in ns['observability'].emit.call_args_list if call.kwargs.get('profile_state') == 'no_bio']
        self.assertEqual(len(events), 1)
        self.assertIs(events[0].kwargs['needs_profile'], True)
        self.assertNotIn(user.full_name, repr(events[0]))

    async def test_sixth_message_still_skips_nickname_review(self):
        ns, _, _, _, update, ctx = handler_fixture(previous=5)
        await ns['tg_message_handler'](update, ctx)
        ns['evaluate_text'].assert_not_awaited()
        ns['punish'].assert_not_awaited()

    async def test_trusted_sender_still_skips_nickname_review(self):
        ns, _, _, _, update, ctx = handler_fixture(trusted=True)
        await ns['tg_message_handler'](update, ctx)
        ns['evaluate_text'].assert_not_awaited()
        ns['punish'].assert_not_awaited()

    async def test_telegram_trace_card_shows_fixed_routing_labels(self):
        message = NS(reply_text=AsyncMock())
        query = NS(from_user=NS(id=99), data='trace_' + 'a' * 24, answer=AsyncMock(), message=message)
        record = dict(update_id=1, chat_id=-1001, message_id=31, message_type='文字',
                      review_status='completed', verdict='正常', events=[dict(category='routing',
                      stage='text_profile_route', status='observed', nickname_included=True,
                      needs_profile=True, uses_nickname=False, profile_required=True,
                      profile_trigger='model_route', profile_state='no_bio')])
        ns = dict(config={'admin_tg_id': 99}, re=re, trace_store=NS(detail=lambda key: record))
        load(ns, 'trace_card_callback')
        await ns['trace_card_callback'](NS(callback_query=query), NS())
        text = message.reply_text.call_args.args[0]
        self.assertIn('昵称输入', text)
        self.assertIn('模型建议补查', text)
        self.assertIn('简介为空', text)


if __name__ == '__main__':
    unittest.main()
