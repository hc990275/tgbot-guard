"""Join/profile failure regression tests: AST-only, no credentials or live APIs."""
import asyncio
from contextvars import ContextVar
import hashlib
import html
import re
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import review_diagnostics as diagnostics
from test_audit_repairs import load


def join_fixture():
    bot = NS(send_message=AsyncMock(), ban_chat_member=AsyncMock(),
             restrict_chat_member=AsyncMock())
    obs = NS(current_id=lambda: 'a' * 24, emit=Mock(), mark_review=Mock())
    ns = dict(time=time, logger=Mock(), observability=obs, _html=html,
              config={'admin_tg_id': 99}, review_diagnostics=diagnostics,
              review_uncertain=ContextVar('join_uncertain', default=False),
              RECENTLY_UNBANNED={}, NEW_MEMBER_REVIEWS={},
              moderation_lock=lambda *args: asyncio.Lock(),
              format_review_log=Mock(return_value='fixture review'),
              INCOMPLETE_REVIEW_ALERTS={}, INCOMPLETE_REVIEW_MESSAGES={})
    load(ns, 'mark_review_failure', 'report_incomplete_review', 'inspect_new_member')
    return ns, bot, obs, NS(id=17, is_bot=False), NS(id=-1001)


class JoinDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    async def test_member_event_passes_current_diagnostic_and_keeps_pending_verdict(self):
        ns, bot, obs, user, chat = join_fixture()
        async def inspect(*args, **kwargs):
            ns['mark_review_failure']('evidence_mismatch', 'profile', 'evidence_not_in_source')
            return False, ''
        ns['_inspect_new_member'] = inspect
        await ns['inspect_new_member'](user, chat, bot)
        text = bot.send_message.call_args.args[1]
        self.assertIn('模型证据与原文不符', text)
        self.assertIn('不在昵称或简介', text)
        self.assertIn('成员权限事件', text)
        self.assertIn('消息 ID：<code>不适用', text)
        self.assertNotIn('旧路径未提供', text)
        self.assertNotIn('未知（无消息对象）', text)
        self.assertEqual(obs.mark_review.call_args.args, ('incomplete', '待复核'))
        bot.ban_chat_member.assert_not_awaited()
        bot.restrict_chat_member.assert_not_awaited()
        self.assertFalse(ns['review_uncertain'].get())

    async def test_join_service_message_keeps_its_real_id_and_type(self):
        ns, bot, _, user, chat = join_fixture()
        async def inspect(*args, **kwargs):
            ns['mark_review_failure']('profile_read_failed', 'profile', 'TimeoutError')
            return False, ''
        ns['_inspect_new_member'] = inspect
        msg = NS(message_id=31, new_chat_members=[user], chat=NS(username='fixture_group'))
        await ns['inspect_new_member'](user, chat, bot, msg=msg)
        text = bot.send_message.call_args.args[1]
        self.assertIn('消息 ID：<code>31</code>', text)
        self.assertIn('入群服务消息', text)
        self.assertIn('资料读取失败', text)
        self.assertIn('TimeoutError', text)
        self.assertNotIn('不适用', text)

    async def test_inherited_diagnostics_are_not_reused_for_this_join(self):
        token = diagnostics.reset()
        try:
            diagnostics.record('policy_missing', 'outer')
            ns, bot, _, user, chat = join_fixture()
            async def inspect(*args, **kwargs):
                ns['mark_review_failure']('evidence_mismatch', 'profile', 'evidence_missing')
                return False, ''
            ns['_inspect_new_member'] = inspect
            await ns['inspect_new_member'](user, chat, bot)
            text = bot.send_message.call_args.args[1]
            self.assertNotIn('提示词未配置', text)
            self.assertIn('未返回', text)
            self.assertEqual(diagnostics.snapshot(), (('policy_missing', 'outer', ''),))
        finally:
            diagnostics.restore(token)

    async def test_parallel_joins_do_not_mix_diagnostic_causes(self):
        token = diagnostics.reset()
        try:
            ns, bot, _, user, chat = join_fixture()
            async def inspect(current, *args, **kwargs):
                code = 'evidence_mismatch' if current.id == 17 else 'profile_read_failed'
                ns['mark_review_failure'](code, 'profile')
                await asyncio.sleep(0)
                return False, ''
            ns['_inspect_new_member'] = inspect
            await asyncio.gather(ns['inspect_new_member'](user, chat, bot),
                                 ns['inspect_new_member'](NS(id=18, is_bot=False), chat, bot))
            messages = [call.args[1] for call in bot.send_message.call_args_list]
            self.assertEqual(sum('模型证据与原文不符' in text for text in messages), 1)
            self.assertEqual(sum('资料读取失败' in text for text in messages), 1)
            self.assertEqual(diagnostics.snapshot(), ())
        finally:
            diagnostics.restore(token)

    async def test_exception_restores_context_without_fake_completion(self):
        token = diagnostics.reset()
        try:
            diagnostics.record('policy_missing', 'outer')
            ns, bot, _, user, chat = join_fixture()
            async def inspect(*args, **kwargs):
                ns['mark_review_failure']('evidence_mismatch', 'profile')
                raise RuntimeError('fixture')
            ns['_inspect_new_member'] = inspect
            with self.assertRaises(RuntimeError):
                await ns['inspect_new_member'](user, chat, bot)
            self.assertFalse(ns['review_uncertain'].get())
            self.assertEqual(diagnostics.snapshot(), (('policy_missing', 'outer', ''),))
            bot.send_message.assert_not_awaited()
        finally:
            diagnostics.restore(token)

    async def test_successful_join_does_not_send_failure_card(self):
        ns, bot, obs, user, chat = join_fixture()
        ns['_inspect_new_member'] = AsyncMock(return_value=(False, ''))
        self.assertEqual(await ns['inspect_new_member'](user, chat, bot), (False, ''))
        bot.send_message.assert_not_awaited()
        self.assertEqual(obs.mark_review.call_args.args, ('completed', '正常'))

    def actual_inspection(self):
        ns, bot, obs, user, chat = join_fixture()
        user.full_name, user.username = '普通群友', 'fixture_user'
        chat.username, chat.title = None, 'fixture'
        bot.get_chat = AsyncMock(return_value=NS(bio='阅读和运动'))
        ns.update(USER_INFO_CACHE={}, CHAT_USERNAMES={}, BANNED_USERS={}, bio_cache={},
                  match_name_keywords=lambda name: '', match_bio_keywords=lambda bio: '',
                  get_emoji_status_id=AsyncMock(return_value=''), EMOJI_STATUS_BLOCK={},
                  emoji_status=NS(is_blocked=lambda *args: None),
                  check_god_banned_full=AsyncMock(return_value=(False, '')),
                  match_any_rule_library=Mock(return_value=''),
                  review_profile=AsyncMock(return_value=(False, '')), _punish=AsyncMock())
        load(ns, '_inspect_new_member')
        return ns, bot, obs, user, chat

    async def test_first_join_profile_lookup_failure_has_type_and_no_raw_error(self):
        ns, bot, _, user, chat = self.actual_inspection()
        bot.get_chat.side_effect = TimeoutError('SENSITIVE_FIXTURE')
        await ns['inspect_new_member'](user, chat, bot)
        text = bot.send_message.call_args.args[1]
        self.assertIn('资料读取失败', text)
        self.assertIn('join_profile', text)
        self.assertIn('TimeoutError', text)
        self.assertNotIn('SENSITIVE_FIXTURE', text)
        self.assertNotIn('旧路径未提供', text)

    async def test_unexpected_join_profile_error_is_not_misreported_as_model_http_failure(self):
        ns, bot, _, user, chat = self.actual_inspection()
        ns['review_profile'].side_effect = RuntimeError('SENSITIVE_FIXTURE')
        await ns['inspect_new_member'](user, chat, bot)
        text = bot.send_message.call_args.args[1]
        self.assertIn('资料审核或处置流程异常', text)
        self.assertIn('RuntimeError', text)
        self.assertNotIn('SENSITIVE_FIXTURE', text)
        self.assertNotIn('模型请求失败', text)


class ProfileEvidenceDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.token = diagnostics.reset()
        self.addCleanup(diagnostics.restore, self.token)
        self.user = NS(id=17, full_name='普通群友', username='fixture_user')
        self.bot = NS(get_chat=AsyncMock(return_value=NS(bio='阅读和运动')))
        self.ns = dict(config={'ad_policy': {'profile_prompt': 'fixture'}},
                       PROFILE_PROMPT='fixture', PROFILE_TTL=300,
                       bio_cache={}, profile_cache={}, AI_STATS={'bio_ok': 0, 'bio_fail': 0},
                       time=time, hashlib=hashlib, re=re, logger=Mock(),
                       squash=lambda text: re.sub(r'[\W_]+', '', text),
                       review_uncertain=ContextVar('profile_uncertain', default=False),
                       is_true=lambda value: value is True,
                       ai_json=AsyncMock(), auto_learn_profile_keyword=Mock())
        load(self.ns, 'valid_ad_evidence', 'evaluate_profile')

    async def invalid(self, evidence, expected_detail):
        self.ns['ai_json'].return_value = {'is_ad': True, 'reason': 'fixture', 'evidence': evidence}
        self.assertEqual(await self.ns['evaluate_profile'](self.bot, self.user), (False, ''))
        self.assertTrue(self.ns['review_uncertain'].get())
        self.assertEqual(diagnostics.snapshot()[-1], ('evidence_mismatch', 'profile', expected_detail))
        self.ns['auto_learn_profile_keyword'].assert_not_called()
        self.assertEqual(self.ns['profile_cache'], {})

    async def test_missing_evidence_is_specific_and_not_learned(self):
        await self.invalid(None, 'evidence_missing')

    async def test_non_string_evidence_is_specific_and_not_learned(self):
        await self.invalid(7, 'evidence_missing')

    async def test_short_source_quote_does_not_relax_four_character_guard(self):
        await self.invalid('群友', 'evidence_too_short')

    async def test_hallucinated_quote_is_not_in_source(self):
        await self.invalid('虚构广告文案', 'evidence_not_in_source')

    async def test_username_is_not_accepted_as_nickname_or_bio_evidence(self):
        await self.invalid(self.user.username, 'evidence_not_in_source')

    async def test_valid_quote_still_returns_ad_and_allows_learning(self):
        self.bot.get_chat.return_value = NS(bio='提供广告代发服务')
        self.ns['ai_json'].return_value = dict(is_ad=True, reason='fixture', evidence='广告代发服务',
                                               name_keyword='', bio_keyword='广告代发')
        self.assertEqual(await self.ns['evaluate_profile'](self.bot, self.user), (True, '简介违规：fixture'))
        self.assertFalse(self.ns['review_uncertain'].get())
        self.assertEqual(diagnostics.snapshot(), ())
        self.ns['auto_learn_profile_keyword'].assert_any_call('bio', '广告代发', '提供广告代发服务')
        self.assertEqual(self.ns['profile_cache'][17][2], (True, '简介违规：fixture'))

    async def test_profile_prompt_explicitly_requires_json_and_allowed_evidence_fields(self):
        self.ns['ai_json'].return_value = dict(is_ad=False, reason='fixture')
        await self.ns['evaluate_profile'](self.bot, self.user)
        prompt = self.ns['ai_json'].call_args.args[0]
        self.assertIn('JSON', prompt)
        for field in ('is_ad', 'reason', 'evidence', 'name_keyword', 'bio_keyword'):
            self.assertIn(field, prompt)
        self.assertIn('不能将用户名', prompt)

    async def test_profile_lookup_records_exception_type_not_exception_message(self):
        self.bot.get_chat.side_effect = TimeoutError('SENSITIVE_FIXTURE')
        self.ns['ai_json'].return_value = dict(is_ad=False, reason='昵称正常')
        self.assertEqual(await self.ns['evaluate_profile'](self.bot, self.user), (False, ''))
        self.assertEqual(diagnostics.snapshot()[-1], ('profile_read_failed', 'profile', 'TimeoutError'))
        self.assertNotIn('SENSITIVE_FIXTURE', diagnostics.describe(diagnostics.snapshot()))
        self.ns['ai_json'].assert_awaited_once()
        self.assertIn('读取失败', self.ns['ai_json'].call_args.args[1])

    async def test_empty_profile_is_profile_insufficient_not_an_unclassified_failure(self):
        self.user.full_name = ''
        self.bot.get_chat.return_value = NS(bio='')
        self.assertEqual(await self.ns['evaluate_profile'](self.bot, self.user), (False, ''))
        self.assertEqual(diagnostics.snapshot()[-1], ('profile_insufficient', 'profile', 'profile_text_too_short'))
        description = diagnostics.describe(diagnostics.snapshot())
        self.assertIn('昵称与简介', description)
        self.assertIn('未请求模型', description)
        self.assertNotIn('SENSITIVE', description)
        self.ns['ai_json'].assert_not_awaited()


if __name__ == '__main__':
    unittest.main()
