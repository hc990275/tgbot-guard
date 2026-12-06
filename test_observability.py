import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
import unittest
import observability as obs
from trace_bot import TraceBot
from telegram.ext import ExtBot


def update(uid=1, mid=2):
    return NS(update_id=uid, effective_chat=NS(id=-1001,type='supergroup'),
              effective_user=NS(id=42),effective_message=NS(message_id=mid,text='SECRET_BODY'))

class StoreTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir='/tmp/opencode');self.addCleanup(self.tmp.cleanup)
        self.now=[10000.0];self.store=obs.Store(self.tmp.name,clock=lambda:self.now[0]);obs._store=self.store
    async def asyncTearDown(self):
        if self.store.flush_task:
            self.store.flush_task.cancel()
            await asyncio.gather(self.store.flush_task,return_exceptions=True)
        obs._store=None
    async def test_identity_dedup_and_edit_separation(self):
        key=self.store.receive(update());self.assertEqual(key,self.store.receive(update()))
        self.assertNotEqual(key,self.store.receive(update(2)))
        self.assertNotIn('SECRET_BODY',json.dumps(self.store.detail(key)))
        self.assertEqual(self.store.health()['windows']['300']['received'],2)

    async def test_digest_excludes_exact_group_message_and_later_review_outcomes(self):
        good = self.store.receive(update(uid=1, mid=7))
        edited = self.store.receive(update(uid=2, mid=7))
        pending = self.store.receive(update(uid=3, mid=8))
        self.store.finish(good, 'completed', '正常')
        self.store.finish(edited, 'completed', '广告')
        self.store.finish(pending, 'incomplete', '待复核')
        self.store.event(good, 'action', 'deleteMessage', 'api_accepted', chat_id=-1002, message_id=7)
        self.store.event(good, 'action', 'deleteMessage', 'failed', chat_id=-1003, message_id=7)
        self.assertFalse(self.store.exclude_digest_update(1, -1001, 7))
        self.assertTrue(self.store.exclude_digest_update(2, -1001, 7))
        self.assertTrue(self.store.exclude_digest_update(3, -1001, 8))
        self.assertEqual(self.store.digest_exclusions(), {(-1001, 7), (-1001, 8), (-1002, 7)})
    async def test_private_command_trace_is_opt_in_and_records_only_safe_spam_metadata(self):
        private = NS(update_id=9, effective_chat=NS(id=42, type='private'),
                     effective_user=NS(id=42), effective_message=NS(message_id=7, text='/spam 4242420001'))
        self.assertIsNone(self.store.receive(private))
        key = self.store.receive(private, include_private=True)
        self.store.event(key, 'routing', 'spam_target', 'id_argument', reply_target_identified=False,
                         target_id=4242420001, command='/spam 4242420001')
        self.store.event(key, 'action', 'banChatMember', 'api_accepted', user_id=4242420001,
                         chat_id=-1001, message_id=71)
        self.store.event(key, 'routing', 'spam_processing_branch', 'user_id_lookup')
        detail = self.store.detail(key)
        self.assertEqual(detail['message_type'], '私聊管理命令')
        for field in ('update_id', 'chat_id', 'message_id', 'user_id'):
            self.assertIsNone(detail[field])
        self.assertEqual([detail['events'][-3]['stage'], detail['events'][-1]['stage']],
                         ['spam_target', 'spam_processing_branch'])
        self.assertEqual(detail['events'][-3]['status'], 'id_argument')
        self.assertIs(detail['events'][-3]['reply_target_identified'], False)
        self.assertNotIn('target_id', detail['events'][-3])
        self.assertNotIn('user_id', detail['events'][-2])
        self.assertNotIn('chat_id', detail['events'][-2])
        self.assertNotIn('4242420001', json.dumps(detail))
        self.store.flush()
        restored = obs.Store(self.tmp.name, clock=lambda: self.now[0])
        self.assertEqual(restored.detail(key), detail)
    async def test_message_entry_can_scope_private_trace_without_leaking_identifiers(self):
        observed = []
        @obs.message_entry
        async def ordinary(update, context):
            observed.append(obs.current_id())
        async def opted_in(update, context):
            observed.append(obs.current_id())
            obs.emit('routing', 'spam_processing_branch', 'user_id_lookup')
        opted_in = obs.message_entry(opted_in, include_private=True)
        private = NS(update_id=10, effective_chat=NS(id=42, type='private'),
                       effective_user=NS(id=42), effective_message=NS(message_id=8, text='/spam 4242420001'))
        await ordinary(private, None)
        self.assertIsNone(observed[-1])
        await opted_in(private, None)
        detail = self.store.detail(observed[-1])
        self.assertIsNotNone(detail)
        self.assertNotIn('4242420001', json.dumps(detail))
        self.assertIsNone(obs.current_id())
    async def test_complete_is_distinct_from_actions(self):
        key=self.store.receive(update());token=obs.bind(key)
        try:
            obs.mark_review('completed','广告')
            obs.emit('action','banChatMember','failed',error_type='Forbidden',body='SECRET')
            obs.emit('audit','evidence','linked',audit_chat_id='-1009',audit_message_id=17)
        finally:obs.reset(token)
        w=self.store.health()['windows']['300'];self.assertEqual(w['review_completed'],1)
        self.assertEqual(w['action_failures'],1);self.assertEqual(w['api_accepted'],0)
        self.assertNotIn('SECRET',json.dumps(self.store.detail(key)))
        self.store.flush();self.assertEqual((Path(self.tmp.name)/'review_traces.json').stat().st_mode & 0o777,0o600)
        restored=obs.Store(self.tmp.name,clock=lambda:self.now[0]);self.assertIsNotNone(restored.detail(key))
    async def test_routing_metadata_is_retained_without_nickname_or_body(self):
        key=self.store.receive(update());token=obs.bind(key)
        try:
            obs.emit('routing','text_profile_route','observed',nickname_included=True,needs_profile=False,
                     uses_nickname=False,profile_required=False,profile_trigger='model_route',
                     profile_state='not_checked',nickname='SECRET_NICKNAME',body='SECRET_BODY')
        finally:obs.reset(token)
        event=self.store.detail(key)['events'][-1]
        self.assertIs(event['nickname_included'],True);self.assertIs(event['needs_profile'],False)
        self.assertEqual(event['profile_state'],'not_checked');self.assertEqual(event['profile_trigger'],'model_route')
        self.assertNotIn('SECRET',json.dumps(event))
    async def test_invalid_routing_values_are_not_persisted_as_text(self):
        key=self.store.receive(update())
        self.store.event(key,'routing','text_profile_route','observed',needs_profile='SECRET',
                         nickname_included='SECRET',uses_nickname='SECRET',profile_required='SECRET',
                         profile_state='SECRET',profile_trigger='SECRET')
        event=self.store.detail(key)['events'][-1]
        for field in ['needs_profile','nickname_included','uses_nickname','profile_required','profile_state','profile_trigger']:
            self.assertNotIn(field,event)
    async def test_profile_counts_states_and_submission_survive_persistence_without_raw_text(self):
        key = self.store.receive(update())
        self.store.event(key, 'diagnostic', 'profile_input', 'observed',
                         nickname_clean_length=1, bio_clean_length=None, profile_read_state='failed',
                         bio_cache_state='bypassed', profile_cache_state='miss', profile_submitted=False,
                         nickname='PRIVATE_NAME', bio='PRIVATE_BIO')
        event = self.store.detail(key)['events'][-1]
        self.assertEqual(event['nickname_clean_length'], 1)
        self.assertIsNone(event['bio_clean_length'])
        self.assertFalse(event['profile_submitted'])
        self.assertNotIn('PRIVATE_', json.dumps(event))
        self.store.flush()
        restored = obs.Store(self.tmp.name, clock=lambda: self.now[0])
        self.assertEqual(restored.detail(key)['events'][-1], event)
    async def test_invalid_profile_diagnostic_values_are_dropped(self):
        key = self.store.receive(update())
        self.store.event(key, 'diagnostic', 'profile_input', 'observed',
                         nickname_clean_length=True, bio_clean_length='PRIVATE',
                         bio_cache_state='PRIVATE', profile_cache_state=10, profile_submitted='true')
        event = self.store.detail(key)['events'][-1]
        for key in ('nickname_clean_length', 'bio_clean_length', 'bio_cache_state',
                    'profile_cache_state', 'profile_submitted'):
            self.assertNotIn(key, event)
    async def test_insufficient_is_counted_separately_from_failure_and_completion_rate(self):
        for uid, status in enumerate(('completed', 'incomplete', 'insufficient'), 1):
            key = self.store.receive(update(uid))
            self.store.finish(key, status, 'fixture')
        self.store.event(key, 'diagnostic', 'profile', 'insufficient', failure_code='profile_insufficient')
        window = self.store.health()['windows']['300']
        self.assertEqual(window['review_insufficient'], 1)
        self.assertEqual(window['review_completed'], 1)
        self.assertEqual(window['review_incomplete'], 1)
        self.assertEqual(window['review_completion_rate'], 50.0)
        self.assertNotIn('profile_insufficient', window['incomplete_reasons'])
    async def test_empty_bio_clear_and_unknown_are_distinct_routing_states(self):
        key=self.store.receive(update())
        for state in ['no_bio','clear','unknown']:
            self.store.event(key,'routing','text_profile_route','observed',profile_state=state,needs_profile=None)
        events=self.store.detail(key)['events'][-3:]
        self.assertEqual([event['profile_state'] for event in events],['no_bio','clear','unknown'])
        self.assertTrue(all(event['needs_profile'] is None for event in events))
    async def test_context_concurrency_and_windows(self):
        @obs.message_entry
        async def handler(u,c):
            await asyncio.sleep(0);obs.mark_review('incomplete');obs.emit('failure','text','incomplete',failure_code='invalid_response')
        await asyncio.gather(handler(update(1),None),handler(update(2),None))
        self.assertEqual(self.store.health()['windows']['300']['review_incomplete'],2)
        self.now[0]+=301
        self.assertEqual(self.store.health()['windows']['300']['received'],0)
        self.assertEqual(self.store.health()['windows']['3600']['received'],2)
        self.assertIsNone(obs.current_id())

    async def test_new_profile_routing_states_are_metadata_only(self):
        key = self.store.receive(update())
        self.store.event(key, 'routing', 'text_profile_route', 'observed',
                         nickname_checked=True, bio_checked=False, profile_read_state='failed',
                         profile_trigger='high_risk_text', profile_state='profile_ad_review',
                         profile_reason='SECRET')
        event = self.store.detail(key)['events'][-1]
        self.assertIs(event['nickname_checked'], True)
        self.assertIs(event['bio_checked'], False)
        self.assertEqual(event['profile_read_state'], 'failed')
        self.assertEqual(event['profile_trigger'], 'high_risk_text')
        self.assertNotIn('SECRET', json.dumps(event))
    async def test_verified_sources_only_accept_boolean_metadata(self):
        key = self.store.receive(update())
        self.store.event(key, 'routing', 'text_profile_route', 'observed', name_violation=True,
                         bio_violation=True, text_violation=False, combined_violation='SECRET',
                         evidence='SECRET_BODY')
        event = self.store.detail(key)['events'][-1]
        self.assertIs(event['name_violation'], True)
        self.assertIs(event['bio_violation'], True)
        self.assertIs(event['text_violation'], False)
        self.assertNotIn('combined_violation', event)
        self.assertNotIn('SECRET', json.dumps(event))
    async def test_pause_and_restart_counts_and_recovery_unknown(self):
        key=self.store.receive(update());self.store.finish(key,'in_progress','unknown');self.store.flush()
        recovered=obs.Store(self.tmp.name,clock=lambda:self.now[0]);self.assertEqual(recovered.detail(key)['review_status'],'incomplete')
        token=obs.bind(key)
        try:obs.emit('system','group_pause','paused',source='manual',chat_id=-1001)
        finally:obs.reset(token)
        self.assertEqual(self.store.health()['windows']['300']['group_pauses'],{'manual':1})
        obs.process_started();self.assertEqual(self.store.health()['windows']['300']['observed_restarts'],0)
        obs.process_started();self.assertEqual(self.store.health()['windows']['300']['observed_restarts'],1)
    async def test_corrupt_persistence_and_write_failure_report_scope_loss(self):
        path=Path(self.tmp.name)/'review_traces.json';path.write_text('bad json')
        bad=obs.Store(self.tmp.name);self.assertTrue(bad.health()['persistence_error'])
        key=self.store.receive(update())
        with patch('observability.atomic_write',side_effect=OSError('fixture')):self.store.flush()
        self.assertTrue(self.store.health()['persistence_error'])
    async def test_background_task_retains_origin_trace(self):
        key=self.store.receive(update());token=obs.bind(key)
        async def background():
            await asyncio.sleep(0);obs.emit('audit','evidence','linked',audit_message_id=91)
        task=asyncio.create_task(background());obs.reset(token);await task
        self.assertEqual(self.store.detail(key)['events'][-1]['audit_message_id'],91)
    async def test_real_bot_transport_records_false_success_and_exception(self):
        key=self.store.receive(update());token=obs.bind(key)
        try:
            bot=TraceBot('123456:FAKE_TEST_TOKEN_NOT_VALID')
            with patch.object(ExtBot,'_do_post',new=AsyncMock(return_value=True)):
                self.assertTrue(await bot._do_post('banChatMember',{'chat_id':-1001,'user_id':42}))
            with patch.object(ExtBot,'_do_post',new=AsyncMock(side_effect=RuntimeError('secret'))):
                with self.assertRaises(RuntimeError):await bot._do_post('deleteMessage',{'chat_id':-1001,'message_id':2})
        finally:obs.reset(token)
        events=self.store.detail(key)['events'];self.assertEqual(events[-2]['status'],'api_accepted');self.assertEqual(events[-1]['status'],'failed')
        self.assertNotIn('secret',json.dumps(events))
