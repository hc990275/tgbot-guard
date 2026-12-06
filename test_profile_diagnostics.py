"""Metadata-only profile diagnostics: synthetic users, no app import or live APIs."""
import asyncio
from contextvars import ContextVar
import hashlib
import html
import re
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import notification_format as fmt
import review_diagnostics as diag
from test_audit_repairs import handler_fixture, load
from test_join_review_diagnostics import join_fixture


def profile_fixture():
    user = NS(id=17, is_bot=False, full_name='春', username='fixture_user')
    bot = NS(get_chat=AsyncMock(return_value=NS(bio='')))
    ns = dict(config={'ad_policy': {'profile_prompt': 'fixture'}}, PROFILE_PROMPT='fixture',
              PROFILE_TTL=300, bio_cache={}, profile_cache={},
              AI_STATS={'bio_ok': 0, 'bio_fail': 0}, time=time, hashlib=hashlib, re=re,
              squash=lambda text: re.sub(r'[\W_]+', '', text), logger=Mock(),
              review_uncertain=ContextVar('input_uncertain', default=False),
              observability=NS(emit=Mock()), is_true=lambda value: value is True,
              ai_json=AsyncMock(return_value={'is_ad': False, 'reason': 'fixture'}),
              auto_learn_profile_keyword=Mock())
    load(ns, 'evaluate_profile', 'review_profile', 'valid_ad_evidence')
    return ns, bot, user


def integrated_join():
    ns, bot, obs, user, chat = join_fixture()
    profile, _, _ = profile_fixture()
    ns.update({key: value for key, value in profile.items()
               if key not in ('observability', 'review_uncertain', 'mark_review_failure',
                              'evaluate_profile', 'review_profile', 'valid_ad_evidence')})
    user.full_name, user.username = '春', 'fixture_user'
    chat.title, chat.username = '测试<群组>', None
    bot.get_chat = AsyncMock(return_value=NS(bio=''))
    ns.update(USER_INFO_CACHE={}, CHAT_USERNAMES={}, BANNED_USERS={},
              match_name_keywords=lambda name: '', match_bio_keywords=lambda bio: '',
              get_emoji_status_id=AsyncMock(return_value=''), EMOJI_STATUS_BLOCK={},
              emoji_status=NS(is_blocked=lambda *args: None),
              check_god_banned_full=AsyncMock(return_value=(False, '')),
              match_any_rule_library=Mock(return_value=''), _punish=AsyncMock())
    load(ns, 'evaluate_profile', 'review_profile', 'valid_ad_evidence', '_inspect_new_member',
         '_is_placeholder_name', '_display_identity')
    return ns, bot, obs, user, chat


class ProfileInputTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        token = diag.reset()
        self.addCleanup(diag.restore, token)
        self.ns, self.bot, self.user = profile_fixture()

    async def test_short_profile_is_not_a_model_or_read_failure(self):
        route = {}
        self.assertEqual(await self.ns['evaluate_profile'](self.bot, self.user, routing=route), (False, ''))
        self.assertEqual(diag.snapshot(), (('profile_insufficient', 'profile', 'profile_text_too_short'),))
        self.assertTrue(self.ns['review_uncertain'].get())
        self.assertEqual(route['profile_state'], 'insufficient')
        self.assertEqual((route['nickname_clean_length'], route['bio_clean_length']), (1, 0))
        self.assertFalse(route['nickname_checked'])
        self.assertFalse(route['bio_checked'])
        self.assertFalse(route['profile_submitted'])
        self.assertEqual(route['profile_read_state'], 'read')
        self.ns['ai_json'].assert_not_awaited()
        self.ns['auto_learn_profile_keyword'].assert_not_called()
        self.assertEqual(self.ns['profile_cache'], {})

    async def test_empty_or_punctuation_profile_has_zero_effective_length(self):
        for name in ('', ' \u200b★🌿！'):
            self.user.full_name = name
            self.ns['bio_cache'].clear()
            self.bot.get_chat.return_value = NS(bio=' …… ')
            route = {}
            await self.ns['evaluate_profile'](self.bot, self.user, routing=route)
            self.assertEqual((route['nickname_clean_length'], route['bio_clean_length']), (0, 0))
            self.assertFalse(route['profile_submitted'])
        self.ns['ai_json'].assert_not_awaited()

    async def test_failed_read_is_unknown_length_not_empty_bio_or_insufficient(self):
        self.bot.get_chat.side_effect = TimeoutError('PRIVATE_ERROR_FIXTURE')
        route = {}
        await self.ns['evaluate_profile'](self.bot, self.user, routing=route)
        self.assertEqual(route['profile_read_state'], 'failed')
        self.assertIsNone(route['bio_clean_length'])
        self.assertEqual(route['profile_state'], 'unknown')
        self.assertFalse(diag.profile_insufficient_only(diag.snapshot()))
        self.assertTrue(all(code == 'profile_read_failed' for code, _, _ in diag.snapshot()))
        self.ns['ai_json'].assert_not_awaited()
        self.assertNotIn('PRIVATE_ERROR_FIXTURE', repr(self.ns['logger'].mock_calls))

    async def test_failed_read_never_uses_old_bio_even_if_cache_is_fresh(self):
        self.ns['bio_cache'][17] = ('PRIVATE_BIO_FIXTURE', time.time())
        route = {'profile_read_state': 'failed'}
        await self.ns['evaluate_profile'](self.bot, self.user, routing=route)
        self.assertEqual(route['bio_cache_state'], 'bypassed')
        self.assertIsNone(route['bio_clean_length'])
        self.bot.get_chat.assert_not_awaited()
        self.ns['ai_json'].assert_not_awaited()
        self.assertNotIn('PRIVATE_BIO_FIXTURE', repr(self.ns['logger'].mock_calls))

    async def test_read_failure_with_usable_name_still_enters_name_only_review(self):
        self.user.full_name = '普通群友'
        route = {'profile_read_state': 'failed'}
        await self.ns['evaluate_profile'](self.bot, self.user, routing=route)
        self.assertTrue(route['nickname_checked'])
        self.assertFalse(route['bio_checked'])
        self.assertTrue(route['profile_submitted'])
        self.ns['ai_json'].assert_awaited_once()
        self.assertIn('读取失败', self.ns['ai_json'].call_args.args[1])
        self.assertIsNone(route['bio_clean_length'])

    async def test_valid_empty_bio_cache_and_missing_result_cache_are_distinct(self):
        self.ns['bio_cache'][17] = ('', time.time())
        route = {}
        await self.ns['review_profile'](self.user, self.bot, routing=route)
        self.assertEqual(route['profile_read_state'], 'cached')
        self.assertEqual(route['bio_cache_state'], 'hit')
        self.assertEqual(route['profile_cache_state'], 'miss')
        self.bot.get_chat.assert_not_awaited()

    async def test_cached_verdict_does_not_claim_a_new_model_submission(self):
        self.user.full_name = '普通群友'
        await self.ns['review_profile'](self.user, self.bot, routing={})
        route = {}
        await self.ns['review_profile'](self.user, self.bot, routing=route)
        self.assertEqual(route['profile_cache_state'], 'hit')
        self.assertFalse(route['profile_submitted'])
        self.assertFalse(route['nickname_checked'])
        self.assertFalse(route['bio_checked'])
        self.ns['ai_json'].assert_awaited_once()
        self.assertIn('本次未重新送审', diag.profile_summary(route))

    async def test_stale_bio_and_verdict_caches_are_reported(self):
        self.user.full_name = '普通群友'
        self.ns['bio_cache'][17] = ('PRIVATE_OLD_BIO', time.time() - 10000)
        self.ns['profile_cache'][17] = ('old', time.time() - 10000, (False, ''))
        route = {}
        await self.ns['review_profile'](self.user, self.bot, routing=route)
        self.assertEqual(route['bio_cache_state'], 'stale')
        self.assertEqual(route['profile_cache_state'], 'stale')
        self.assertTrue(route['profile_submitted'])
        self.assertNotIn('PRIVATE_OLD_BIO', self.ns['ai_json'].call_args.args[1])

    async def test_diagnostic_logs_and_events_contain_only_counts_and_states(self):
        self.user.full_name = 'PRIVATE_NAME_FIXTURE'
        self.bot.get_chat.return_value = NS(bio='PRIVATE_BIO_FIXTURE')
        await self.ns['evaluate_profile'](self.bot, self.user, routing={})
        emitted = self.ns['observability'].emit.call_args
        self.assertEqual(emitted.args, ('diagnostic', 'profile_input', 'observed'))
        self.assertEqual(emitted.kwargs['user_id'], 17)
        self.assertTrue(emitted.kwargs['profile_submitted'])
        self.assertNotIn('PRIVATE_', repr(emitted))
        self.assertNotIn('PRIVATE_', repr(self.ns['logger'].mock_calls))

    async def test_context_does_not_submit_joint_request_after_profile_is_insufficient(self):
        self.ns.update(TEXT_PROMPT='fixture', profile_review_trigger=AsyncMock(return_value=True))
        load(self.ns, 'evaluate_message_context')
        self.ns['bio_cache'][17] = ('字', time.time())
        self.user.full_name = ''
        route = {}
        result = await self.ns['evaluate_message_context'](self.bot, self.user, '普通聊天', routing=route)
        self.assertEqual(result, (False, '', 'insufficient'))
        self.ns['ai_json'].assert_not_awaited()


class MessageClassificationTests(unittest.IsolatedAsyncioTestCase):
    async def run_case(self, text_failure=False):
        ns, _, _, _, update, context = handler_fixture()
        ns['observability'] = NS(mark_review=Mock(), emit=Mock())
        async def text_review(*args, **kwargs):
            if text_failure:
                ns['mark_review_failure']('invalid_response', 'text', 'schema')
            return False, '', None
        async def profile_review(*args, **kwargs):
            ns['mark_review_failure']('profile_insufficient', 'profile', 'profile_text_too_short')
            kwargs['routing'].update(nickname_clean_length=1, bio_clean_length=0,
                profile_read_state='read', bio_cache_state='hit', profile_cache_state='miss',
                profile_submitted=False, nickname_checked=False, bio_checked=False)
            return False, '', 'insufficient'
        ns['evaluate_text'].side_effect = text_review
        ns['evaluate_message_context'].side_effect = profile_review
        await ns['tg_message_handler'](update, context)
        ns['punish'].assert_not_awaited()
        return ns

    async def test_message_profile_insufficiency_keeps_separate_status_and_metadata(self):
        ns = await self.run_case()
        self.assertEqual(ns['observability'].mark_review.call_args.args, ('insufficient', '资料不足，未送审'))
        route = ns['report_incomplete_review'].call_args.kwargs['routing']
        self.assertEqual(route['nickname_clean_length'], 1)
        self.assertFalse(route['profile_submitted'])
        self.assertEqual(route['profile_cache_state'], 'miss')

    async def test_text_model_failure_is_not_hidden_by_short_profile(self):
        ns = await self.run_case(text_failure=True)
        self.assertEqual(ns['observability'].mark_review.call_args.args, ('incomplete', '待复核'))
        entries = ns['report_incomplete_review'].call_args.kwargs['diagnostics']
        self.assertFalse(diag.profile_insufficient_only(entries))
        self.assertTrue(any(code == 'invalid_response' for code, _, _ in entries))


class JoinInputTests(unittest.IsolatedAsyncioTestCase):
    async def test_member_event_card_has_event_identity_and_no_fake_failure(self):
        ns, bot, obs, user, chat = integrated_join()
        user.full_name = '<春>'
        await ns['inspect_new_member'](user, chat, bot)
        card = bot.send_message.call_args.args[1]
        self.assertIn('ℹ️ 资料不足，未送审', card)
        self.assertNotIn('未识别', card)
        self.assertNotIn('模型请求失败', card)
        self.assertIn('&lt;春&gt;', card)
        self.assertIn('@fixture_user', card)
        self.assertIn('测试&lt;群组&gt;', card)
        self.assertIn('不适用（成员权限事件）', card)
        self.assertIn('昵称有效长度：1', card)
        self.assertIn('简介有效长度：0', card)
        self.assertIn('不代表审核通过', card)
        self.assertEqual(obs.mark_review.call_args.args, ('insufficient', '资料不足，未送审'))
        ns['ai_json'].assert_not_awaited()
        ns['_punish'].assert_not_awaited()
        bot.restrict_chat_member.assert_not_awaited()
        bot.ban_chat_member.assert_not_awaited()

    async def test_join_reads_bio_only_once_and_reuses_that_snapshot(self):
        ns, bot, _, user, chat = integrated_join()
        user.full_name = '普通群友'
        bot.get_chat.return_value = NS(bio='PRIVATE_CURRENT_BIO')
        ns['bio_cache'][17] = ('PRIVATE_OLD_BIO', time.time())
        await ns['inspect_new_member'](user, chat, bot)
        bot.get_chat.assert_awaited_once_with(17)
        ns['ai_json'].assert_awaited_once()
        payload = ns['ai_json'].call_args.args[1]
        self.assertIn('PRIVATE_CURRENT_BIO', payload)
        self.assertNotIn('PRIVATE_OLD_BIO', payload)
        bot.send_message.assert_not_awaited()

    async def test_shared_cache_change_cannot_replace_this_event_snapshot(self):
        ns, bot, _, user, chat = integrated_join()
        user.full_name = '普通群友'
        bot.get_chat.return_value = NS(bio='PRIVATE_CURRENT_BIO')
        async def overwrite_cache(*args):
            ns['bio_cache'][17] = ('PRIVATE_OTHER_EVENT_BIO', time.time())
            return ''
        ns['get_emoji_status_id'].side_effect = overwrite_cache
        await ns['inspect_new_member'](user, chat, bot)
        payload = ns['ai_json'].call_args.args[1]
        self.assertIn('PRIVATE_CURRENT_BIO', payload)
        self.assertNotIn('PRIVATE_OTHER_EVENT_BIO', payload)
        bot.get_chat.assert_awaited_once()

    async def test_missing_chat_response_is_read_failure_not_an_empty_profile(self):
        ns, bot, obs, user, chat = integrated_join()
        bot.get_chat.return_value = None
        await ns['inspect_new_member'](user, chat, bot)
        card = bot.send_message.call_args.args[1]
        self.assertIn('资料读取失败', card)
        self.assertNotIn('ℹ️ 资料不足，未送审', card)
        self.assertEqual(obs.mark_review.call_args.args, ('incomplete', '待复核'))

    async def test_join_failed_read_does_not_retry_or_fall_back_to_old_bio(self):
        ns, bot, obs, user, chat = integrated_join()
        bot.get_chat.side_effect = TimeoutError('PRIVATE_EXCEPTION')
        ns['bio_cache'][17] = ('PRIVATE_OLD_BIO', time.time())
        await ns['inspect_new_member'](user, chat, bot)
        bot.get_chat.assert_awaited_once_with(17)
        ns['ai_json'].assert_not_awaited()
        card = bot.send_message.call_args.args[1]
        self.assertIn('资料读取失败', card)
        self.assertIn('简介有效长度：未知', card)
        self.assertNotIn('资料不足，未送审', card)
        self.assertNotIn('PRIVATE_', card)
        self.assertEqual(obs.mark_review.call_args.args, ('incomplete', '待复核'))

    async def test_completely_empty_join_is_not_silently_marked_normal(self):
        ns, bot, obs, user, chat = integrated_join()
        user.full_name = ''
        await ns['inspect_new_member'](user, chat, bot)
        self.assertIn('资料不足，未送审', bot.send_message.call_args.args[1])
        self.assertEqual(obs.mark_review.call_args.args[0], 'insufficient')

    async def test_parallel_join_lengths_are_not_mixed(self):
        ns, bot, _, user, chat = integrated_join()
        other = NS(id=18, is_bot=False, full_name='', username=None)
        await asyncio.gather(ns['inspect_new_member'](user, chat, bot),
                             ns['inspect_new_member'](other, chat, bot))
        cards = [call.args[1] for call in bot.send_message.call_args_list]
        self.assertEqual(sum('昵称有效长度：1' in card for card in cards), 1)
        self.assertEqual(sum('昵称有效长度：0' in card for card in cards), 1)
        self.assertFalse(ns['review_uncertain'].get())

    async def test_join_service_message_is_not_rechecked_as_inviter_empty_speech(self):
        ns, msg, _, _, update, context = handler_fixture()
        msg.new_chat_members = [NS(id=17, is_bot=False, full_name='春', username=None)]
        ns['inspect_new_member'] = AsyncMock(return_value=(False, ''))
        await ns['tg_message_handler'](update, context)
        ns['inspect_new_member'].assert_awaited_once()
        ns['evaluate_text'].assert_not_awaited()
        ns['evaluate_message_context'].assert_not_awaited()
        ns['punish'].assert_not_awaited()


class NotificationIdentityTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        bot = NS(send_message=AsyncMock())
        ns = dict(logger=Mock(), time=time, INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={},
                  _html=html, config={'log_channel': '@sink'}, re=re, USER_INFO_CACHE={},
                  observability=NS(current_id=lambda: None))
        load(ns, '_is_placeholder_name', '_display_identity', 'report_incomplete_review')
        return ns, bot

    async def card(self, **kwargs):
        ns, bot = self.fixture()
        ns['USER_INFO_CACHE'].update(kwargs.pop('cache', {}))
        await ns['report_incomplete_review'](bot, -1001, 17, 'fixture',
            diagnostics=(('profile_insufficient', 'profile', 'profile_text_too_short'),), **kwargs)
        return bot.send_message.call_args.args[1]

    async def test_member_without_message_can_use_identity_cache(self):
        text = await self.card(cache={17: {'full_name': '缓存群友', 'username': 'cached_fixture'}},
                               event_type='成员权限事件')
        self.assertIn('缓存群友', text)
        self.assertIn('@cached_fixture', text)

    async def test_event_user_wins_over_inviter_and_cache(self):
        inviter = NS(id=99, full_name='错误邀请者', username='wrong_inviter')
        target = NS(id=17, full_name='正确群友', username='target_fixture')
        text = await self.card(msg=NS(from_user=inviter, new_chat_members=[target]), event_user=target,
                               cache={17: {'full_name': '旧昵称'}})
        self.assertIn('正确群友', text)
        self.assertNotIn('错误邀请者', text)
        self.assertNotIn('wrong_inviter', text)
        self.assertNotIn('旧昵称', text)

    async def test_service_message_selects_the_matching_member(self):
        text = await self.card(msg=NS(from_user=NS(id=99, full_name='错误邀请者'),
            new_chat_members=[NS(id=18, full_name='另一群友'), NS(id=17, full_name='目标群友')]))
        self.assertIn('目标群友', text)
        self.assertNotIn('另一群友', text)
        self.assertNotIn('错误邀请者', text)

    async def test_wrong_event_user_and_unknown_identity_remain_id_only(self):
        text = await self.card(event_user=NS(id=18, full_name='错误对象'), event_type='成员权限事件')
        self.assertIn('🙋 用户：<code>17</code>', text)
        self.assertNotIn('错误对象', text)

    async def test_placeholder_cache_does_not_appear_as_real_name(self):
        text = await self.card(cache={17: {'full_name': '用户_17', 'username': 'cached_fixture'}})
        self.assertNotIn('用户_17', text)
        self.assertIn('@cached_fixture', text)

    async def test_read_failure_takes_precedence_over_insufficient_card_title(self):
        ns, bot = self.fixture()
        await ns['report_incomplete_review'](bot, -1001, 17, 'fixture', diagnostics=(
            ('profile_insufficient', 'profile', 'profile_text_too_short'),
            ('profile_read_failed', 'profile', 'TimeoutError')))
        text = bot.send_message.call_args.args[1]
        self.assertTrue(text.startswith('🔎 未识别'))
        self.assertIn('资料读取失败', text)


class MetadataContractTests(unittest.TestCase):
    def test_metadata_rejects_raw_strings_invalid_numbers_and_states(self):
        raw = dict(nickname_clean_length='PRIVATE', bio_clean_length=True,
                   bio_cache_state='PRIVATE', profile_cache_state=['PRIVATE'],
                   profile_read_state={'PRIVATE': True}, profile_submitted='true',
                   nickname='PRIVATE_NAME', bio='PRIVATE_BIO')
        self.assertEqual(diag.profile_metadata(raw), {})
        for value in (-1, 1000001, 1.5):
            self.assertEqual(diag.profile_metadata({'nickname_clean_length': value}), {})
        self.assertEqual(diag.profile_metadata({'bio_clean_length': None}), {'bio_clean_length': None})
        self.assertEqual(diag.profile_metadata({'bio_clean_length': 0}), {'bio_clean_length': 0})

    def test_summary_only_renders_whitelisted_fields(self):
        summary = fmt.profile_diagnostics(dict(nickname_clean_length=1, bio_clean_length=None,
            profile_read_state='failed', profile_cache_state='miss', profile_submitted=False,
            nickname='PRIVATE_NAME', bio='PRIVATE_BIO', arbitrary='PRIVATE_TEXT'))
        self.assertIn('昵称有效长度：1', summary)
        self.assertIn('未知（未取得资料）', summary)
        self.assertIn('不能当作空简介', summary)
        self.assertNotIn('PRIVATE_', summary)

    def test_no_or_mixed_diagnostics_cannot_be_classified_insufficient(self):
        short = ('profile_insufficient', 'profile', 'profile_text_too_short')
        self.assertTrue(diag.profile_insufficient_only((short,)))
        for entries in ((), (short, ('invalid_response', 'profile', 'schema')),
                        (('content_insufficient', 'text', 'empty_text'),)):
            self.assertFalse(diag.profile_insufficient_only(entries))

    def test_insufficiency_is_emitted_as_diagnostic_not_failure(self):
        token = diag.reset()
        try:
            ns = dict(review_uncertain=ContextVar('classification', default=False),
                      observability=NS(emit=Mock()))
            load(ns, 'mark_review_failure')
            ns['mark_review_failure']('profile_insufficient', 'profile', 'profile_text_too_short')
            self.assertEqual(ns['observability'].emit.call_args.args, ('diagnostic', 'profile', 'insufficient'))
            self.assertTrue(ns['review_uncertain'].get())
        finally:
            diag.restore(token)


class TraceCardDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_telegram_details_include_fixed_diagnostics_not_source_text(self):
        message = NS(reply_text=AsyncMock())
        query = NS(from_user=NS(id=99), data='trace_' + 'a' * 24, answer=AsyncMock(), message=message)
        item = dict(update_id=1, chat_id=-1001, message_id=None, message_type='成员权限事件',
                    review_status='insufficient', verdict='资料不足，未送审', events=[dict(
                        category='diagnostic', stage='profile_input', status='observed',
                        nickname_clean_length=1, bio_clean_length=0, profile_read_state='read',
                        bio_cache_state='hit', profile_cache_state='miss', profile_submitted=False,
                        nickname='PRIVATE_NAME', bio='PRIVATE_BIO')])
        ns = dict(config={'admin_tg_id': 99}, re=re, trace_store=NS(detail=lambda key: item))
        load(ns, 'trace_card_callback')
        await ns['trace_card_callback'](NS(callback_query=query), NS())
        text = message.reply_text.call_args.args[0]
        self.assertIn('昵称有效长度：1', text)
        self.assertIn('简介有效长度：0', text)
        self.assertIn('资料送审：本次未送审', text)
        self.assertNotIn('PRIVATE_', text)


if __name__ == '__main__':
    unittest.main()
