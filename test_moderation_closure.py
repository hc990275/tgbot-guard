"""Synthetic closure tests: no credentials, Telegram traffic or model requests."""
import asyncio
import hashlib
import html
import json
import re
import time
import unittest
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import action_result as actions
import notification_format as fmt
from review_verdict import profile_findings
from telegram.error import BadRequest
from test_audit_repairs import handler_fixture, load
from test_manual_review import fixture as manual_fixture


class FieldClosureTests(unittest.IsolatedAsyncioTestCase):
    def profile(self, **answer):
        ns = dict(config={'ad_policy': {'profile_prompt': 'fixture'}}, PROFILE_PROMPT='fixture',
                  PROFILE_TTL=300, bio_cache={42: ('提供广告代发服务 联系客服', time.time())}, profile_cache={},
                  AI_STATS={'bio_ok': 0, 'bio_fail': 0}, time=time, hashlib=hashlib, re=re,
                  squash=lambda value: re.sub(r'[\W_]+', '', value), logger=Mock(),
                  review_uncertain=ContextVar('closure_profile', default=False),
                  is_true=lambda value: value is True, auto_learn_profile_keyword=Mock(),
                  ai_json=AsyncMock(return_value=dict(is_ad=True, reason='fixture', **answer)))
        load(ns, 'evaluate_profile', 'valid_ad_evidence')
        return ns, NS(id=42, full_name='批量招募代理', username='fixture')

    async def test_only_name_violation_learns_name_not_normal_bio(self):
        ns, user = self.profile(name_is_ad=True, name_evidence='批量招募代理', name_keyword='招募代理',
                                bio_is_ad=False, bio_keyword='广告代发')
        route = {}
        bad, reason = await ns['evaluate_profile'](object(), user, routing=route)
        self.assertTrue(bad)
        self.assertIn('昵称违规', reason)
        self.assertEqual(route['violation_sources'], ['name'])
        ns['auto_learn_profile_keyword'].assert_called_once_with('name', '招募代理', user.full_name)

    async def test_bio_violation_does_not_import_normal_name_keyword(self):
        ns, user = self.profile(name_is_ad=False, name_keyword='招募代理', bio_is_ad=True,
                                bio_evidence='广告代发服务', bio_keyword='广告代发')
        self.assertTrue((await ns['evaluate_profile'](object(), user, routing={}))[0])
        ns['auto_learn_profile_keyword'].assert_called_once_with('bio', '广告代发', '提供广告代发服务 联系客服')

    async def test_valid_field_survives_other_field_hallucination(self):
        ns, user = self.profile(name_is_ad=True, name_evidence='批量招募代理', name_keyword='招募代理',
                                bio_is_ad=True, bio_evidence='不存在的广告证据', bio_keyword='广告代发')
        route = {}
        self.assertTrue((await ns['evaluate_profile'](object(), user, routing=route))[0])
        self.assertTrue(ns['review_uncertain'].get())
        self.assertEqual(route['violation_sources'], ['name'])
        ns['auto_learn_profile_keyword'].assert_called_once_with('name', '招募代理', user.full_name)

    async def test_keyword_from_nonviolating_part_of_same_field_is_not_learned(self):
        ns, user = self.profile(name_is_ad=False, bio_is_ad=True,
                                bio_evidence='广告代发服务', bio_keyword='联系客服')
        self.assertTrue((await ns['evaluate_profile'](object(), user, routing={}))[0])
        ns['auto_learn_profile_keyword'].assert_not_called()

    async def test_manual_summary_is_derived_from_verified_fields_not_raw_summary(self):
        ns, msg, bot = manual_fixture()
        ns['ai_json'].return_value.update(is_ad=False, profile_is_ad=True,
            profile_evidence='个人兴趣介绍', profile_reason='fixture')
        result = await ns['check_specific_message'](msg, bot)
        self.assertTrue(result['is_ad'])
        self.assertFalse(result['message_ad'])
        self.assertTrue(result['needs_review'])
        self.assertEqual(result['violation_sources'], ['bio'])

    async def test_manual_bad_text_evidence_does_not_erase_valid_nickname(self):
        ns, msg, bot = manual_fixture()
        msg.from_user.full_name = '批量招募代理'
        ns['ai_json'].return_value.update(is_ad=True, message_is_ad=True,
            message_evidence='不存在的正文', profile_is_ad=True,
            name_is_ad=True, name_evidence='批量招募代理', name_keyword='招募代理', bio_is_ad=False)
        ns['auto_learn_profile_keyword'], ns['auto_learn_phrase'], ns['auto_learn_ad_keyword'] = Mock(), Mock(), Mock()
        result = await ns['check_specific_message'](msg, bot, learn=True)
        self.assertTrue(result['is_ad'])
        self.assertEqual(result['violation_sources'], ['name'])
        self.assertEqual(result['text_result'], '证据不符')
        ns['auto_learn_profile_keyword'].assert_called_once_with('name', '招募代理', msg.from_user.full_name)
        ns['auto_learn_phrase'].assert_not_called()
        ns['auto_learn_ad_keyword'].assert_not_called()

    async def test_manual_readonly_has_no_learning_even_for_valid_violations(self):
        ns, msg, bot = manual_fixture()
        ns['ai_json'].return_value.update(is_ad=True, profile_is_ad=True,
            profile_evidence='个人兴趣介绍', bio_keyword='兴趣介绍')
        ns['auto_learn_profile_keyword'], ns['auto_learn_phrase'], ns['auto_learn_ad_keyword'] = Mock(), Mock(), Mock()
        self.assertTrue((await ns['check_specific_message'](msg, bot, learn=False))['is_ad'])
        for key in ('auto_learn_profile_keyword', 'auto_learn_phrase', 'auto_learn_ad_keyword'):
            ns[key].assert_not_called()

    async def test_manual_missing_other_fields_keeps_verified_field_and_marks_incomplete(self):
        ns, msg, bot = manual_fixture()
        ns['ai_json'].return_value = dict(is_ad=True, reason='fixture', name_is_ad=False,
                                          bio_is_ad=True, bio_evidence='个人兴趣介绍')
        result = await ns['check_specific_message'](msg, bot)
        self.assertTrue(result['is_ad'])
        self.assertTrue(result['needs_review'])
        self.assertEqual(result['violation_sources'], ['bio'])

    async def test_invalid_explicit_profile_flags_cannot_be_reported_as_clear(self):
        ns, msg, bot = manual_fixture()
        ns['ai_json'].return_value.update(name_is_ad='true', bio_is_ad=False)
        result = await ns['check_specific_message'](msg, bot)
        self.assertFalse(result['checked'])
        self.assertFalse(result['is_ad'])
        self.assertTrue(result['needs_review'])

    async def test_handler_uses_profile_violation_after_text_evidence_rejected(self):
        ns, msg, user, chat, update, context = handler_fixture(text='兼职开工')
        ns['observability'] = NS(mark_review=Mock(), emit=Mock())
        async def text_review(*args, **kwargs):
            ns['review_uncertain'].set(True)
            return False, '', None
        async def profile_review(*args, **kwargs):
            kwargs['routing'].update(violation_sources=['name'], profile_read_state='failed')
            return True, '昵称违规：批量招募代理', 'ad'
        ns['evaluate_text'].side_effect = text_review
        ns['evaluate_message_context'].side_effect = profile_review
        await ns['tg_message_handler'](update, context)
        ns['punish'].assert_awaited_once()
        call = ns['punish'].call_args
        self.assertFalse(call.kwargs['direct_ban'])  # AI首次仍禁言，不能用本次学习秒封。
        self.assertIn('昵称违规', call.args[3])
        self.assertIn('不冒充正文违规', call.kwargs['text'])
        self.assertEqual(ns['observability'].mark_review.call_args.args, ('completed', '广告'))
        ns['report_incomplete_review'].assert_not_awaited()

    async def test_delayed_automatic_punishment_respects_newly_whitelisted_user(self):
        ns = dict(moderation_lock=lambda *args: asyncio.Lock(), review_release_exempt=lambda uid: True,
                  _punish=AsyncMock())
        load(ns, 'punish')
        await ns['punish'](object(), NS(id=42), NS(id=-1001), '旧判定', NS())
        ns['_punish'].assert_not_awaited()

    async def test_failed_blacklist_guard_does_not_claim_ban_or_deletion_success(self):
        ns, msg, user, chat, update, context = handler_fixture()
        ns['BANNED_USERS']['42'] = {'reason': 'fixture'}
        ns['ensure_permanent_ban'].side_effect = RuntimeError('denied')
        msg.delete.return_value = False
        ns['spawn'] = lambda coroutine: asyncio.create_task(coroutine)
        await ns['tg_message_handler'](update, context)
        await asyncio.sleep(0)
        result = ns['send_audit_log'].call_args.kwargs['result_text']
        self.assertIn('本群封禁未确认', result)
        self.assertIn('删除未确认', result)
        self.assertNotIn('永久封禁', result)

    def test_legacy_quote_present_in_both_fields_has_no_false_attribution(self):
        evidence = '批量招募代理'
        found, invalid = profile_findings({'evidence': evidence}, evidence, evidence,
                                          lambda quote, source: bool(quote and quote in source))
        self.assertEqual(found, {})
        self.assertIn('ambiguous_profile_source', invalid)


def action_fixture():
    ns = dict(config={'trusted': []}, ROOT=Path('/not-used'), time=time, json=json, asyncio=asyncio,
              fast_track=NS(remove=Mock()), FAST_TRACK={}, RECENTLY_UNBANNED={}, UNBAN_CHALLENGES={},
              pending={}, timers={}, save_state=Mock(), USER_INFO_CACHE={}, add_banned_user=Mock(),
              group_control=NS(states={'-1001': {'title': '甲群'}, '-1002': {'title': '乙群'}}),
              ensure_permanent_ban=AsyncMock(return_value=True), cross_group_slots=asyncio.Semaphore(8),
              CROSS_BAN_GROUP_TIMEOUT=30.0,
              purge_user_messages=AsyncMock(return_value=dict(known=2, accepted=2, failed=0, unknown=0)),
              settings=NS(save=Mock(), root=Path('/not-used')), atomic_write=Mock(), logger=Mock(),
              record_audit=AsyncMock(), record_action_receipt=AsyncMock(), purge_ban_records=Mock(return_value=(True, True)),
              UNBAN_SUPPRESS_SECONDS=180, moderation_lock=lambda *args: asyncio.Lock())
    load(ns, 'ban_user_everywhere', 'unban_user_everywhere', 'blacklist_user', 'whitelist_user', 'unban_and_restore_user')
    bot = NS(get_chat_member=AsyncMock(return_value=NS(status='kicked', until_date=None)),
             unban_chat_member=AsyncMock(return_value=True))
    return ns, bot


class ActionClosureTests(unittest.IsolatedAsyncioTestCase):
    async def test_ban_receipt_lists_confirmation_acceptance_failure_and_unknown(self):
        ns, bot = action_fixture()
        ns['group_control'].states.update({'-1003': {'title': '丙群'}, '-1004': {'title': '丁群'}})
        async def api(bot, cid, uid, **kwargs):
            if cid == -1003:
                raise RuntimeError('not allowed')
            if cid == -1004:
                raise TimeoutError('request outcome unknown')
        async def member(cid, uid):
            if cid == -1002:
                raise TimeoutError('verify unavailable')
            return NS(status='kicked', until_date=None)
        ns['ensure_permanent_ban'].side_effect, bot.get_chat_member.side_effect = api, member
        result = await ns['ban_user_everywhere'](42, 'fixture', bot)
        self.assertEqual(int(result), 1)
        data = result.as_dict()
        self.assertEqual((data['total'], data['confirmed'], data['accepted'], data['failed'], data['unknown']), (4, 1, 1, 1, 1))
        self.assertEqual({row['chat_id'] for row in result.rows}, {-1001, -1002, -1003, -1004})
        self.assertEqual(ns['purge_user_messages'].await_count, 4)
        for row in result.rows:
            self.assertEqual(row['cleanup']['accepted'], 2)
            self.assertIn('revoke_messages', row)
        self.assertIn('全消息撤回请求失败', result.summary())
        self.assertNotIn('request outcome unknown', result.summary())

    async def test_ban_receipt_retries_a_lagging_state_before_reporting_unknown(self):
        # 线上 #1829：banChatMember 已被接受，但紧接着的回查仍是旧状态，
        # 卡片因此显示「未确认」。短暂延迟后重查应得到确认。
        bot = NS(get_chat_member=AsyncMock(side_effect=[
            NS(status='restricted', until_date=None),
            NS(status='kicked', until_date=None)]))
        result = await actions.ban_receipt(bot, -1001, 42)
        self.assertEqual(result['status'], 'confirmed')
        self.assertEqual(bot.get_chat_member.await_count, 2)

    async def test_ban_receipt_gives_up_after_bounded_attempts(self):
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='member')))
        result = await actions.ban_receipt(bot, -1001, 42, attempts=2)
        self.assertEqual(result['status'], 'unknown')
        self.assertEqual(bot.get_chat_member.await_count, 2)
        self.assertEqual(result['error_type'], 'state_not_permanent_ban')

    async def test_temporary_ban_or_missing_until_date_is_not_permanent_confirmation(self):
        for member in (NS(status='kicked', until_date=datetime.now(timezone.utc) + timedelta(hours=1)),
                       NS(status='kicked'), NS(status='member')):
            bot = NS(get_chat_member=AsyncMock(return_value=member))
            result = await actions.ban_receipt(bot, -1001, 42)
            self.assertEqual(result['status'], 'unknown')

    async def test_unconfirmed_ban_stats_count_lagging_state(self):
        # /api/status 暴露的计数器：每次回查仍未确认就 +1，并记下最近一次群与原因。
        before = actions.ban_unconfirmed_stats()
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='member')))
        result = await actions.ban_receipt(bot, -1003, 42, attempts=1)
        self.assertEqual(result['status'], 'unknown')
        after = actions.ban_unconfirmed_stats()
        self.assertEqual(after['total'], before['total'] + 1)
        self.assertEqual(after['last_chat_id'], -1003)
        self.assertEqual(after['last_error'], 'state_not_permanent_ban')
        self.assertGreaterEqual(after['last_at'], before['last_at'])

    async def test_blacklist_removes_whitelist_suppression_challenges_and_old_timers(self):
        ns, bot = action_fixture()
        ns['config']['trusted'] = [42]
        ns['FAST_TRACK']['42'], ns['RECENTLY_UNBANNED'][42], ns['UNBAN_CHALLENGES'][42] = 'fixture', 999999, {}
        timer = Mock()
        ns['pending']['-1001:42'], ns['timers']['-1001:42'] = {}, timer
        result = await ns['blacklist_user'](bot, 42)
        self.assertEqual(result, 2)
        self.assertNotIn(42, ns['config']['trusted'])
        for key in ('RECENTLY_UNBANNED', 'UNBAN_CHALLENGES'):
            self.assertNotIn(42, ns[key])
        self.assertEqual(ns['pending'], {})
        timer.cancel.assert_called_once()
        ns['add_banned_user'].assert_called_once()
        self.assertEqual(ns['ensure_permanent_ban'].await_count, 2)

    async def test_cleanup_failure_does_not_change_confirmed_ban_or_drop_other_chat(self):
        ns, bot = action_fixture()
        ns['purge_user_messages'].side_effect = [RuntimeError('PRIVATE ERROR'),
            dict(known=1, accepted=1, failed=0, unknown=0)]
        result = await ns['ban_user_everywhere'](42, 'fixture', bot)
        self.assertEqual(int(result), 2)
        self.assertEqual(ns['purge_user_messages'].await_count, 2)
        self.assertEqual(sum(bool(row['cleanup'].get('incomplete')) for row in result.rows), 1)
        self.assertNotIn('PRIVATE ERROR', result.summary())
        self.assertIn('补删未完成', result.summary())

    async def test_whitelist_attempts_all_groups_but_holds_local_state_on_partial_failure(self):
        ns, bot = action_fixture()
        async def member(cid, uid):
            return NS(status='left' if cid == -1001 else 'kicked')
        bot.get_chat_member.side_effect = member
        result = await ns['whitelist_user'](bot, 42)
        self.assertNotIn(42, ns['config']['trusted'])
        ns['purge_ban_records'].assert_not_called()
        self.assertEqual(bot.unban_chat_member.await_count, 2)
        self.assertEqual(result.as_dict()['confirmed'], 1)
        self.assertEqual(result.as_dict()['failed'], 1)
        self.assertEqual(result.as_dict()['total'], 2)

    async def test_unban_network_failure_is_unknown_and_explicit_rejection_is_failed(self):
        ns, bot = action_fixture()
        for response, error, status in ((False, None, 'failed'), (None, TimeoutError('fixture'), 'unknown')):
            bot.unban_chat_member.return_value, bot.unban_chat_member.side_effect = response, error
            outcome = {}
            self.assertFalse(await ns['unban_and_restore_user'](bot, -1001, 42, outcome=outcome))
            self.assertEqual(outcome['status'], status)

    async def test_missing_telegram_user_is_skipped_and_local_blacklist_is_cleared(self):
        ns, bot = action_fixture()
        bot.unban_chat_member.side_effect = BadRequest('Participant_id_invalid')
        outcome = {}
        self.assertFalse(await ns['unban_and_restore_user'](bot, -1001, 42, outcome=outcome))
        self.assertEqual(outcome['status'], 'skipped')
        self.assertEqual(outcome['error_type'], 'participant_absent')
        self.assertIn('不在该群', outcome['skip_reason'])

        result = await ns['unban_user_everywhere'](bot, 42)
        self.assertTrue(result.state_committed)
        self.assertEqual([row['status'] for row in result.rows], ['skipped', 'skipped'])
        ns['purge_ban_records'].assert_called_once_with(42)
        self.assertIn(42, ns['config']['trusted'])
        self.assertEqual(ns['record_audit'].call_args.args[2],
                         '已移出本地黑名单（该账号不在受控群）')

    async def test_mixed_real_and_missing_groups_still_commit_local_state(self):
        ns, bot = action_fixture()

        async def member(cid, uid):
            if cid == -1001:
                return NS(status='left')
            raise BadRequest('Participant_id_invalid')

        bot.get_chat_member.side_effect = member
        result = await ns['unban_user_everywhere'](bot, 42)
        self.assertTrue(result.state_committed)
        self.assertEqual({row['chat_id']: row['status'] for row in result.rows},
                         {-1001: 'confirmed', -1002: 'skipped'})
        self.assertEqual(ns['record_audit'].call_args.args[2], '已解封（部分群无该成员）')

    async def test_restore_never_grants_all_permissions_when_group_defaults_unknown(self):
        ns, bot = action_fixture()
        bot.get_chat_member.return_value = NS(status='restricted')
        bot.get_chat, bot.restrict_chat_member = AsyncMock(return_value=NS(permissions=None)), AsyncMock()
        outcome = {}
        self.assertFalse(await ns['unban_and_restore_user'](bot, -1001, 42, outcome=outcome))
        self.assertEqual(outcome['status'], 'unknown')
        bot.restrict_chat_member.assert_not_awaited()

    async def test_restore_uses_default_permissions_and_requires_verification(self):
        ns, bot = action_fixture()
        defaults = NS(to_dict=lambda: {'can_send_messages': True, 'can_send_photos': False})
        bot.get_chat = AsyncMock(return_value=NS(permissions=defaults))
        bot.restrict_chat_member = AsyncMock(return_value=True)
        bot.get_chat_member.side_effect = [NS(status='restricted'), NS(status='restricted',
            can_send_messages=True, can_send_photos=False)]
        self.assertTrue(await ns['unban_and_restore_user'](bot, -1001, 42))
        self.assertIs(bot.restrict_chat_member.call_args.kwargs['permissions'], defaults)
        bot.get_chat_member.side_effect = [NS(status='restricted'), NS(status='restricted',
            can_send_messages=False, can_send_photos=False)]
        self.assertFalse(await ns['unban_and_restore_user'](bot, -1001, 42))

    async def test_receipt_does_not_reply_to_a_command_that_has_been_deleted(self):
        ns = dict(logger=Mock())
        load(ns, 'reply_action_receipt')
        msg = NS(chat=NS(send_message=AsyncMock()), reply_text=AsyncMock(side_effect=RuntimeError('message deleted')))
        await ns['reply_action_receipt'](msg, actions.ActionResult('ban'))
        msg.reply_text.assert_not_awaited()
        msg.chat.send_message.assert_awaited_once()

    async def test_no_targets_does_not_claim_success_or_target_private_chats(self):
        ns, bot = action_fixture()
        ns['group_control'].states = {'99': {}, 'invalid': {}}
        result = await ns['ban_user_everywhere'](42, 'fixture', bot, chat_id=99)
        self.assertEqual(result.as_dict()['total'], 0)
        self.assertIn('没有可执行', result.summary())
        ns['ensure_permanent_ban'].assert_not_awaited()

    async def test_serialization_is_reentrant_and_conflicting_actions_cannot_interleave(self):
        ns, bot = action_fixture()
        ns['config']['trusted'] = [42]
        calls = []
        started, release = asyncio.Event(), asyncio.Event()
        async def ban(bot, cid, uid, **kwargs):
            calls.append(('ban', cid))
            started.set()
            await release.wait()
        unbanned = set()
        async def unban(cid, uid, **kwargs):
            calls.append(('unban', cid))
            unbanned.add(cid)
            return True
        async def member(cid, uid):
            return NS(status='left' if cid in unbanned else 'kicked', until_date=None)
        ns['ensure_permanent_ban'].side_effect, bot.get_chat_member.side_effect = ban, member
        bot.unban_chat_member.side_effect = unban
        for name, position in (('blacklist_user', 1), ('whitelist_user', 1),
                               ('ban_user_everywhere', 0), ('unban_user_everywhere', 1)):
            ns[name] = actions.serialize_user_action(ns[name], position)
        black = asyncio.create_task(ns['blacklist_user'](bot, 42))
        await started.wait()
        white = asyncio.create_task(ns['whitelist_user'](bot, 42))
        await asyncio.sleep(0)
        self.assertNotIn(42, ns['config']['trusted'])
        self.assertFalse(white.done())
        release.set()
        await asyncio.wait_for(asyncio.gather(black, white), timeout=2)
        self.assertIn(42, ns['config']['trusted'])
        self.assertEqual([kind for kind, _ in calls], ['ban', 'ban', 'unban', 'unban'])
        self.assertNotIn(42, actions._user_actions)

    async def test_cancelled_lock_waiter_does_not_leak_or_unlock_another_action(self):
        async with actions.user_action_lock(42):
            async def wait():
                async with actions.user_action_lock(42):
                    self.fail('cancelled waiter acquired')
            task = asyncio.create_task(wait())
            await asyncio.sleep(0)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertIn(42, actions._user_actions)
        self.assertNotIn(42, actions._user_actions)

    def test_large_html_receipt_is_split_without_losing_any_target(self):
        result = actions.ActionResult('ban', [dict(chat_id=-1000-i, title=f'目标{i:03d}' + '<群&😀>' * 20,
                                                   status='unknown', error_type='TimeoutError') for i in range(150)])
        chunks = fmt.action_result(result)
        joined = '\n'.join(chunks)
        self.assertGreater(len(chunks), 1)
        for row in result.rows:
            self.assertEqual(joined.count(f'目标{abs(row["chat_id"])-1000:03d}'), 1)
            self.assertNotIn(str(row['chat_id']), joined)
            self.assertNotIn('TimeoutError', joined)
        self.assertNotIn('<群', joined)
        from html.parser import HTMLParser
        for chunk in chunks:
            class Reader(HTMLParser):
                text = ''
                def handle_data(self, data): self.text += data
            reader = Reader(); reader.feed(chunk)
            self.assertLess(len(reader.text.encode('utf-16-le')) // 2, 3900)
            self.assertEqual(chunk.count('<blockquote'), chunk.count('</blockquote>'))


class AuditGroupTitleTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self):
        ns = dict(config={'log_channel': '@fixture_sink'}, _html=html, asyncio=asyncio,
                  USER_INFO_CACHE={}, CHAT_USERNAMES={}, CHAT_TITLES={}, logger=Mock(),
                  _display_identity=lambda *args: ('Fixture', '@fixture'), _is_placeholder_name=lambda name: False,
                  user_profile_link=lambda uid, username='', name='': (
                      f"<a href='https://t.me/{username or uid}'>{name or uid}</a>"),
                  operator_profile_line=lambda operator, cause=None: '',
                  get_chat_title=lambda cid: '原群',
                  get_chat_link=lambda cid, *args: f'https://t.me/c/{abs(cid)}/999999999',
                  get_next_audit_seq=lambda: 1, beijing_now=lambda: datetime.now(timezone.utc),
                  audit_ai_model_label=lambda: 'fixture-model',
                  audit_ai_elapsed_label=lambda: '1.20s',
                  record_action_receipt=AsyncMock())
        load(ns, 'send_audit_log')
        bot = NS(get_chat=AsyncMock(), send_message=AsyncMock(return_value=NS(message_id=1)),
                 edit_message_text=AsyncMock())
        user = NS(id=42, full_name='Fixture', username='fixture')
        return ns, bot, user

    async def test_numeric_title_uses_current_group_name_and_escapes_it(self):
        for cached in (True, False):
            ns = dict(config={'log_channel': '@fixture_sink'}, _html=html, asyncio=asyncio,
                      USER_INFO_CACHE={}, CHAT_USERNAMES={}, CHAT_TITLES={}, logger=Mock(),
                      _display_identity=lambda *args: ('Fixture', '@fixture'), _is_placeholder_name=lambda name: False,
                      user_profile_link=lambda uid, username='', name='': (
                          f"<a href='https://t.me/{username or uid}'>{name or uid}</a>"),
                      operator_profile_line=lambda operator, cause=None: '',
                      get_chat_title=lambda cid: '<原群&>' if cached else str(cid),
                      get_chat_link=lambda *args: 'https://t.me/c/1001/999999999',
                      get_next_audit_seq=lambda: 1, beijing_now=lambda: datetime.now(timezone.utc),
                      audit_ai_model_label=lambda: 'fixture-model',
                      audit_ai_elapsed_label=lambda: '1.20s')
            load(ns, 'send_audit_log')
            bot = NS(get_chat=AsyncMock(return_value=NS(id=-1001, title='<原群&>')),
                     send_message=AsyncMock(return_value=NS(message_id=1)))
            user = NS(id=42, full_name='Fixture', username='fixture')
            await ns['send_audit_log'](bot, '-1001', -1001, user, 'fixture', 'fixture', 'fixture')
            text = bot.send_message.call_args.kwargs['text']
            self.assertIn('&lt;原群&amp;&gt;</a>', text)
            self.assertNotIn('(<code>-1001</code>)', text)
            self.assertIn('(<code>42</code>)', text)
            self.assertNotIn('>-1001</a>', text)
            self.assertEqual(bot.get_chat.await_count, 0 if cached else 1)

    async def test_audit_embeds_linked_compact_results_without_duplicate_receipt(self):
        ns, bot, user = self.fixture()
        result = actions.ActionResult('ban', [
            dict(chat_id=-1001, title='<甲&😀>', status='confirmed', current_state='banned',
                 revoke_messages='accepted',
                 cleanup=dict(known=1, accepted=1, failed=0, unknown=0)),
            dict(chat_id=-1002, title='乙群', status='unknown', stage='ban_verify',
                 error_type='state_not_permanent_ban')], notes=['已移出信任/加速免审名单'])
        await ns['send_audit_log'](bot, '原群', -1001, user, '永久封禁', '词库命中', '',
                                   action_receipt=result, evidence_text='<快照&😀>')
        text = bot.send_message.call_args.kwargs['text']
        self.assertIn('封禁目标群组：2 个', text)
        self.assertIn('&lt;甲&amp;😀&gt;</a>：已封禁', text)
        self.assertIn('乙群</a>：未确认', text)
        self.assertNotIn('-1001', text)
        self.assertNotIn('ban_verify', text)
        self.assertNotIn('补删', text)
        self.assertNotIn('全消息撤回请求', text)
        self.assertNotIn('已移出信任', text)
        self.assertEqual(text.count('<blockquote expandable'), 2)
        ns['record_action_receipt'].assert_not_awaited()
        self.assertEqual(result.as_dict()['groups'][0]['cleanup']['accepted'], 1)

    async def test_labels_and_time_follow_snapshot_then_trace(self):
        ns, bot, user = self.fixture()
        ns['observability'] = NS(current_id=lambda: 'a' * 24, emit=Mock())
        await ns['send_audit_log'](bot, '原群', -1001, user, '进群 · 永久封禁',
                                   '命中简介词库「示例词」', '', evidence_text='已保存快照')
        text = bot.send_message.call_args.kwargs['text']
        self.assertNotIn('判定依据', text)
        self.assertIn('命中规则', text)
        self.assertIn('进群 · 永久封禁', text)
        self.assertLess(text.index('违规内容快照'), text.index('处理标识'))
        self.assertLess(text.index('处理标识'), text.index('记录时间'))

    async def test_large_audit_sends_complete_separate_receipt(self):
        ns, bot, user = self.fixture()
        result = actions.ActionResult('ban', [dict(chat_id=-1000-i, title=f'目标{i:03d}' + '群'*100,
                                                 status='unknown') for i in range(30)])
        await ns['send_audit_log'](bot, '原群', -1001, user, '永久封禁', 'fixture', '',
                                   action_receipt=result)
        text = bot.send_message.call_args.kwargs['text']
        self.assertIn('完整逐群详情见后续回执', text)
        self.assertNotIn('目标000', text)
        ns['record_action_receipt'].assert_awaited_once_with(bot, 42, result)

    async def test_edit_keeps_compact_receipt_and_no_duplicate_send(self):
        ns, bot, user = self.fixture()
        result = actions.ActionResult('ban', [dict(chat_id=-1001, title='甲群', status='confirmed',
                                                     current_state='banned')])
        await ns['send_audit_log'](bot, '原群', -1001, user, '永久封禁', 'fixture', '',
                                   action_receipt=result, edit_msg_id=9)
        self.assertIn('甲群</a>：已封禁', bot.edit_message_text.call_args.kwargs['text'])
        bot.send_message.assert_not_awaited()
        ns['record_action_receipt'].assert_not_awaited()

    async def test_failed_audit_falls_back_to_receipt_without_retrying_audit(self):
        ns, bot, user = self.fixture()
        bot.send_message.side_effect = RuntimeError('fixture')
        result = actions.ActionResult('ban', [dict(chat_id=-1001, title='甲群', status='confirmed')])
        self.assertIsNone(await ns['send_audit_log'](bot, '原群', -1001, user, '永久封禁', 'fixture', '',
                                                    action_receipt=result))
        self.assertEqual(bot.send_message.await_count, 1)
        ns['record_action_receipt'].assert_awaited_once_with(bot, 42, result)

    async def test_oversized_reason_does_not_silently_truncate_target_receipt(self):
        ns, bot, user = self.fixture()
        result = actions.ActionResult('ban', [dict(chat_id=-1001, title='甲群', status='confirmed')])
        await ns['send_audit_log'](bot, '原群', -1001, user, '永久封禁', '😀' * 2100, '',
                                   action_receipt=result)
        text = bot.send_message.call_args.kwargs['text']
        self.assertLessEqual(fmt.visible_units(text), 3900)
        self.assertNotIn('甲群', text)
        self.assertIn('记录时间', text)
        self.assertRegex(text.rstrip(), r'记录时间</b>：[0-9-]{10} [0-9:]{8}$')
        ns['record_action_receipt'].assert_awaited_once_with(bot, 42, result)

    async def test_record_and_reply_receipts_use_existing_group_links(self):
        ns, bot, _ = self.fixture()
        ns['record_action_receipt'] = None
        load(ns, 'record_action_receipt', 'reply_action_receipt', 'resolve_target_identity')
        message = NS(chat=NS(send_message=AsyncMock()))
        result = actions.ActionResult('ban', [dict(chat_id=-1001, title='甲群', status='confirmed',
                                                     current_state='banned')])
        await ns['record_action_receipt'](bot, 42, result)
        await ns['reply_action_receipt'](message, result)
        for text in (bot.send_message.call_args.args[1], message.chat.send_message.call_args.args[0]):
            self.assertIn('https://t.me/c/1001/999999999', text)
            self.assertIn('甲群</a>：已封禁', text)
            self.assertNotIn('-1001', text)

    def test_visible_units_decodes_entities_and_counts_emoji(self):
        self.assertEqual(fmt.visible_units('<b>&amp;😀</b>'), 3)


class CallbackClosureTests(unittest.IsolatedAsyncioTestCase):
    def fixture(self, action='review'):
        message = NS(reply_markup=object(), reply_text=AsyncMock())
        query = NS(data='irv_' + action + ':fixture', answer=AsyncMock(), edit_message_text=AsyncMock(), message=message)
        original = NS(chat=NS(id=-1001, title='原群'), delete=AsyncMock(return_value=True))
        receipt = actions.ActionResult('ban', [dict(chat_id=-1001, title='原群', status='confirmed')])
        ns = dict(Update=object, ContextTypes=NS(DEFAULT_TYPE=object), time=time, logger=Mock(),
                  _html=html, USER_INFO_CACHE={}, asyncio=asyncio,
                  _display_identity=lambda uid, username='', full_name='': (full_name or f'用户{uid}',
                                                                           f'@{username}' if username else '无用户名'),
                  user_profile_link=lambda uid, username='', name='': (
                      f"<a href='https://t.me/{username or uid}'>{name or uid}</a>"),
                  _is_placeholder_name=lambda name: False,
                  INCOMPLETE_REVIEW_MESSAGES={'fixture': (original, 42, -1001, time.time())},
                  is_source_manager=AsyncMock(return_value=True), reply_action_receipt=AsyncMock(),
                  check_specific_message=AsyncMock(return_value=dict(checked=True, is_ad=True, reasons=['昵称违规'])),
                  blacklist_user=AsyncMock(return_value=receipt), whitelist_user=AsyncMock(return_value=receipt))
        load(ns, 'incomplete_review_callback', 'resolve_target_identity')
        return ns, query, original, NS(callback_query=query, effective_user=NS(id=99)), NS(bot=object())

    async def test_only_source_group_admin_or_superadmin_is_authorized(self):
        ns = dict(config={'admin_tg_id': 99}, asyncio=asyncio)
        load(ns, 'is_source_manager')
        bot = NS(get_chat_member=AsyncMock(return_value=NS(status='member')))
        self.assertFalse(await ns['is_source_manager'](bot, 7, -1001))
        bot.get_chat_member.assert_awaited_once_with(-1001, 7)
        self.assertTrue(await ns['is_source_manager'](bot, 99, -1001))
        bot.get_chat_member.return_value.status = 'administrator'
        self.assertTrue(await ns['is_source_manager'](bot, 7, -1001))
        self.assertFalse(await ns['is_source_manager'](bot, 7, 99))

    async def test_review_button_does_not_delete_ban_unban_or_learn(self):
        ns, query, original, update, context = self.fixture()
        await ns['incomplete_review_callback'](update, context)
        ns['check_specific_message'].assert_awaited_once_with(original, context.bot, learn=False)
        ns['blacklist_user'].assert_not_awaited()
        ns['whitelist_user'].assert_not_awaited()
        original.delete.assert_not_awaited()
        self.assertIn('未处罚、未写词库', query.edit_message_text.call_args.args[0])
        self.assertIn('fixture', ns['INCOMPLETE_REVIEW_MESSAGES'])

    async def test_enforce_button_uses_verified_profile_verdict_and_removes_entry(self):
        ns, query, original, update, context = self.fixture('enforce')
        await ns['incomplete_review_callback'](update, context)
        ns['check_specific_message'].assert_awaited_once_with(original, context.bot, learn=True)
        ns['blacklist_user'].assert_awaited_once()
        original.delete.assert_awaited_once()
        self.assertNotIn('fixture', ns['INCOMPLETE_REVIEW_MESSAGES'])
        ns['reply_action_receipt'].assert_awaited_once()

    async def test_enforce_unverified_result_does_not_punish(self):
        ns, query, original, update, context = self.fixture('enforce')
        ns['check_specific_message'].return_value = dict(checked=False, is_ad=False)
        await ns['incomplete_review_callback'](update, context)
        ns['blacklist_user'].assert_not_awaited()
        original.delete.assert_not_awaited()
        self.assertIn('fixture', ns['INCOMPLETE_REVIEW_MESSAGES'])

    async def test_expired_unauthorized_and_malformed_buttons_do_not_execute(self):
        for kind in ('expired', 'unauthorized', 'malformed', 'missing'):
            ns, query, original, update, context = self.fixture('ban')
            if kind == 'expired':
                ns['INCOMPLETE_REVIEW_MESSAGES']['fixture'] = (original, 42, -1001, time.time() - 90000)
            elif kind == 'unauthorized':
                ns['is_source_manager'].return_value = False
            elif kind == 'malformed':
                query.data = 'irv_ban'
            else:
                ns['INCOMPLETE_REVIEW_MESSAGES'].clear()
            await ns['incomplete_review_callback'](update, context)
            ns['blacklist_user'].assert_not_awaited()
            ns['whitelist_user'].assert_not_awaited()
            ns['check_specific_message'].assert_not_awaited()

    async def test_double_click_is_claimed_once_and_send_failure_does_not_reapply(self):
        ns, query, original, update, context = self.fixture('ban')
        started, release = asyncio.Event(), asyncio.Event()
        async def ban(*args, **kwargs):
            started.set()
            await release.wait()
            return actions.ActionResult('ban')
        ns['blacklist_user'].side_effect = ban
        first = asyncio.create_task(ns['incomplete_review_callback'](update, context))
        await started.wait()
        await ns['incomplete_review_callback'](update, context)
        self.assertIn('请勿重复', query.answer.call_args.args[0])
        query.edit_message_text.side_effect = RuntimeError('send failed')
        release.set()
        await first
        await ns['incomplete_review_callback'](update, context)
        ns['blacklist_user'].assert_awaited_once()
        self.assertFalse(ns['INCOMPLETE_REVIEW_BUSY'])

    async def test_authorization_await_cannot_replay_already_completed_record(self):
        ns, query, original, update, context = self.fixture('ban')
        auth_started, auth_release = asyncio.Event(), asyncio.Event()
        async def authorize(*args):
            auth_started.set()
            await auth_release.wait()
            return True
        ns['is_source_manager'].side_effect = authorize
        second = asyncio.create_task(ns['incomplete_review_callback'](update, context))
        await auth_started.wait()
        ns['INCOMPLETE_REVIEW_MESSAGES'].pop('fixture')
        auth_release.set()
        await second
        ns['blacklist_user'].assert_not_awaited()
        self.assertIn('未重复执行', query.answer.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
