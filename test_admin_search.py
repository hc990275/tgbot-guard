import asyncio
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
from unittest.mock import Mock
import unittest
import ast

import admin_search


def fixture():
    return {'config': {'keywords': ['test exact', 'ＦＯＯ bar'], 'phrases': ['other phrase'],
                       'trusted': [111], 'web_password': 'fixture-secret', 'web_secret': 'fixture-session',
                       'ai_api_key': 'fixture-key', 'bot_token': 'fixture-token',
                       'ai_providers': [{'id': 'fixture', 'name': 'Demo provider', 'model': 'test-model',
                                         'api_key': 'backup-secret', 'base_url': 'https://credential-user:pass@example.invalid'}],
                       'ad_policy': {'text_prompt': 'full prompt searchable words'}, 'ad_rules': {'buttons': ['test button']}},
            'learning': {'entries': [{'kind': 'bio', 'word': 'test learning', 'source': 'original test source', 'promoted': False}]},
            'banned': {'42': {'full_name': 'test nickname', 'reason': 'test reason', 'chat_title': 'Demo'}},
            'god': {'43': {'reason': 'test upstream', 'info': 'details'}},
            'groups': {'-1001': {'title': 'test group', 'enabled': True}},
            'fast_track': {'44': 'test fast'}, 'emoji': {'blocked': [{'id': '45', 'note': 'test emoji'}]}}


class SearchTests(unittest.TestCase):
    def test_all_sources_full_search_and_paths(self):
        state = fixture(); before = deepcopy(state)
        data = admin_search.search(state, 'test')
        self.assertEqual(data['counts']['keywords'], 1)
        self.assertEqual(data['counts']['learning'], 1)
        self.assertEqual(data['counts']['people'], 4)
        self.assertTrue(data['counts']['groups'])
        for result in data['results']:
            self.assertIn('path', result); self.assertNotIn('_body', result)
            self.assertEqual(admin_search.resolve(state, result['id'])['id'], result['id'])
        self.assertEqual(state, before)

    def test_secrets_and_credentials_not_searchable_or_serialized(self):
        state = fixture()
        state['banned']['42']['info'] = 'fixture-secret backup-secret Authorization: Bearer abc\nlogin@example.invalid'
        for secret in ('fixture-secret', 'backup-secret', 'fixture-key', 'fixture-token', 'credential-user', 'login@example.invalid'):
            self.assertEqual(admin_search.search(state, secret)['total'], 0)
        encoded = json.dumps(admin_search.search(state, 'test'))
        for secret in ('fixture-secret', 'backup-secret', 'fixture-key', 'fixture-token', 'login@example.invalid'):
            self.assertNotIn(secret, encoded)

    def test_pages_categories_normalization_and_removed_target(self):
        state = fixture(); state['config']['keywords'] = ['word' + str(i) for i in range(71)]
        data = admin_search.search(state, 'word', 'keywords', 60)
        self.assertEqual(data['total'], 71); self.assertEqual(len(data['results']), 11)
        self.assertEqual(len(admin_search.search(state, 'word', 'keywords')['results']), 20)
        result = data['results'][0]; state['config']['keywords'].remove(result['target']['word'])
        self.assertIsNone(admin_search.resolve(state, result['id']))
        self.assertEqual(admin_search.search(fixture(), 'foo BAR')['total'], 1)
        self.assertEqual(admin_search.search(fixture(), '跨群广播')['counts']['features'], 1)

    def test_log_limit_is_explicit_and_cache_tracks_append(self):
        with tempfile.TemporaryDirectory(dir='/tmp/opencode') as directory:
            root = Path(directory); path = root / 'bot_runtime.log'
            path.write_text('2026-11-21 01:00:00 INFO app: very old\n' * 15)
            window = admin_search.LogWindow(root); window.MAX_BYTES = 140
            records, scope = window.read()
            self.assertTrue(scope['truncated']); self.assertEqual(scope['max_bytes_per_file'], 140)
            self.assertIs(window.read()[0], records)
            with path.open('a') as stream: stream.write('2026-11-22 01:00:00 WARNING app: appended\n')
            self.assertTrue(any('appended' in record['raw'] for _, record in window.read()[0]))

    def test_log_window_scope_rotations_and_no_arbitrary_paths(self):
        with tempfile.TemporaryDirectory(dir='/tmp/opencode') as directory:
            root = Path(directory)
            (root / 'bot_runtime.log').write_text('2026-11-21 01:00:00 WARNING app: user=42 message=99 test failure\n')
            (root / 'bot_runtime.log.1').write_text('2026-11-20 01:00:00 INFO app: prior test\n')
            (root / 'unrelated.log').write_text('secret unrelated')
            (root / 'bot_runtime.log.3').symlink_to(root / 'unrelated.log')
            window = admin_search.LogWindow(root); logs, scope = window.read()
            self.assertEqual(scope['records'], 2)
            self.assertNotIn('bot_runtime.log.3', scope['files'])
            result = admin_search.search(fixture(), 'message=99', logs=logs, scope=scope)
            self.assertEqual(result['counts']['logs'], 1)
            key = result['results'][0]['id']
            self.assertIn('message=99', admin_search.resolve(fixture(), key, logs)['snippet'])
            (root / 'bot_runtime.log').write_text('2026-11-22 01:00:00 INFO app: rotated\n')
            self.assertIsNone(admin_search.resolve(fixture(), key, window.read()[0]))


class SearchEndpointTests(unittest.IsolatedAsyncioTestCase):
    def namespace(self):
        from aiohttp import web
        tree = ast.parse(Path(__file__).with_name('app.py').read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'handle_admin_search')
        ns = dict(admin_search=admin_search, web=web, asyncio=asyncio, re=__import__('re'),
                  is_authed=lambda request: False, admin_search_slots=asyncio.Semaphore(2),
                  admin_search_logs=NS(read=lambda: ([], {})), admin_search_snapshot=Mock(side_effect=lambda: fixture()), logger=Mock())
        exec(compile(ast.Module(body=[fn], type_ignores=[]), '<search-endpoint>', 'exec'), ns)
        return ns

    async def test_auth_first_validation_and_readonly_pagination(self):
        ns = self.namespace()
        self.assertEqual((await ns['handle_admin_search'](NS(query={'q': 'test'}))).status, 401)
        ns['admin_search_snapshot'].assert_not_called()
        ns['is_authed'] = lambda request: True
        for query in ({'q': ''}, {'q': 'x' * 101}, {'q': 'test', 'offset': '-1'}, {'q': 'test', 'category': 'unknown'}, {'id': '../etc/passwd'}):
            self.assertEqual((await ns['handle_admin_search'](NS(query=query))).status, 400)
        response = await ns['handle_admin_search'](NS(query={'q': 'test'}))
        self.assertEqual(response.status, 200); self.assertEqual(response.headers['Cache-Control'], 'no-store')
        result = json.loads(response.text)['results'][0]
        self.assertEqual((await ns['handle_admin_search'](NS(query={'id': result['id']}))).status, 200)
        self.assertEqual((await ns['handle_admin_search'](NS(query={'id': '0' * 24}))).status, 404)

    async def test_worker_failure_reports_unavailable_not_clean_empty_result(self):
        ns = self.namespace(); ns['is_authed'] = lambda request: True
        ns['admin_search_snapshot'].side_effect = OSError('fixture-secret')
        response = await ns['handle_admin_search'](NS(query={'q': 'test'}))
        self.assertEqual(response.status, 503); self.assertNotIn('fixture-secret', response.text)
        self.assertEqual(ns['admin_search_slots']._value, 2)

    async def test_cancelled_request_keeps_slot_until_worker_exits(self):
        import threading
        ns = self.namespace(); ns['is_authed'] = lambda request: True
        started = threading.Event(); stop = threading.Event()
        def blocked_read():
            started.set(); stop.wait(timeout=3); return [], {}
        ns['admin_search_logs'].read = blocked_read
        request = asyncio.create_task(ns['handle_admin_search'](NS(query={'q': 'test'})))
        try:
            await asyncio.to_thread(started.wait, 2)
            request.cancel()
            with self.assertRaises(asyncio.CancelledError): await request
            self.assertEqual(ns['admin_search_slots']._value, 1)
        finally:
            stop.set()
        # Reacquiring both slots waits for the actual worker's release callback.
        await asyncio.wait_for(ns['admin_search_slots'].acquire(), timeout=2)
        await asyncio.wait_for(ns['admin_search_slots'].acquire(), timeout=2)
        ns['admin_search_slots'].release(); ns['admin_search_slots'].release()
