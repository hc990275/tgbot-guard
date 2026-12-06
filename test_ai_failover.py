import ast
import asyncio
from contextvars import ContextVar
import json
import logging
from pathlib import Path
import tempfile
import time
import unittest

import httpx
from aiohttp import web
from ai_failover import Failover, validate_order
from env_config import EnvSettings


def configuration():
    providers = [dict(id=x, name=x, base_url=f'https://{x}.example/v1',
                      api_key=f'test-{x}', model=f'model-{x}', ua_profile='none') for x in 'abc']
    return dict(ai_providers=providers, active_provider_id='a', ai_fallback_order=list('abc'),
                ai_base_url=providers[0]['base_url'], ai_api_key='test-a', ai_model='model-a',
                ai_timeout=20, ai_retries=1)


class FailoverTest(unittest.IsolatedAsyncioTestCase):
    def test_selection_and_recovery(self):
        now = [100.0]
        f = Failover(lambda: now[0])
        cfg = configuration()
        chain = f.candidates(cfg)
        self.assertEqual([p['id'] for p in chain], list('abc'))
        f.failed(chain[0]); f.failed(chain[2])
        self.assertEqual([p['id'] for p in f.candidates(cfg)], ['b'])
        f.succeeded(chain[2])
        self.assertEqual([p['id'] for p in f.candidates(cfg)], ['b', 'c'])
        now[0] += 61
        self.assertEqual([p['id'] for p in f.candidates(cfg)], list('abc'))

    def test_order_validation(self):
        ps = configuration()['ai_providers']
        self.assertEqual(validate_order(['c', 'b', 'a'], ps), ['c', 'b', 'a'])
        for order in ([], ['a', 'a'], ['unknown'], ['a', 'b', 'c', 'd'], 'abc', [None]):
            with self.assertRaises(ValueError):
                validate_order(order, ps)

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as d:
            settings = EnvSettings(d)
            cfg = settings.load()
            cfg.update(configuration())
            settings.save(cfg)
            loaded = EnvSettings(d).load()
            self.assertEqual(loaded['ai_fallback_order'], list('abc'))
            self.assertEqual(loaded['active_provider_id'], 'a')
            self.assertEqual(loaded['ai_providers'], cfg['ai_providers'])

    async def run_call(self, responses, call_kwargs=None, user_content='test'):
        cfg = configuration()
        calls = []
        bodies = []
        async def handler(request):
            body = json.loads(request.content)
            bodies.append(body)
            calls.append((request.url.host, body['model'], request.headers['authorization']))
            result = responses[len(calls) - 1]
            if isinstance(result, Exception):
                raise result
            status, data = result
            return httpx.Response(status, json=data)
        async def allowed():
            return True
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            ns = dict(config=cfg, ai_failover=Failover(), httpx=httpx, time=time,
                      review_uncertain=ContextVar('uncertain', default=False), review_allowed=allowed,
                      get_ai_http_client=lambda: client, llm_headers=lambda h, p: h,
                      parse_json_loose=json.loads, AI_STATS={'ok': 0, 'fail': 0}, logger=logging.getLogger('test'),
                      AI_TRACE=ContextVar('ai_trace', default={'model': '-', 'provider': '-', 'elapsed': 0.0}),
                      AI_TRACE_TOTAL=ContextVar('ai_trace_total', default=0.0))
            tree = ast.parse(Path('app.py').read_text())
            helpers = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                       and n.name in ('ai_api_type', 'normalize_reasoning_effort',
                                      'ai_reasoning_effort', 'ai_request_timeout',
                                      'build_ai_request', 'parse_ai_content')]
            funcs = [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'ai_json']
            exec(compile(ast.Module(body=helpers + funcs, type_ignores=[]), 'app.py', 'exec'), ns)
            ns['mark_review_failure'] = lambda *args: ns['review_uncertain'].set(True)
            ns['BODIES'] = bodies
            result = await ns['ai_json']('test', user_content, **(call_kwargs or {}))
            return result, calls, ns

    async def test_timeout_http_error_then_success(self):
        ok = {'choices': [{'message': {'content': json.dumps({'is_ad': False, 'reason': 'normal'})}}]}
        result, calls, ns = await self.run_call([httpx.ConnectTimeout('test'), (503, {}), (200, ok)])
        self.assertFalse(result['is_ad'])
        self.assertGreater(ns['AI_TRACE_TOTAL'].get(), 0)
        self.assertEqual(calls, [(f'{x}.example', f'model-{x}', f'Bearer test-{x}') for x in 'abc'])
        self.assertFalse(ns['review_uncertain'].get())

    async def test_invalid_reply_and_all_failed(self):
        result, calls, ns = await self.run_call([(200, {'choices': []}), (429, {}), (502, {})])
        self.assertIsNone(result)
        self.assertEqual(len(calls), 3)
        self.assertTrue(ns['review_uncertain'].get())

    async def test_manual_review_repairs_bad_quote_and_stops_within_shared_budget(self):
        from review_verdict import manual_feedback
        source = '任务招募，参考100—900元/张。想接这类活的联系这里'
        def check(data):
            return manual_feedback(data, [source], '', '', lambda q,s,min_chars=4:
                                   isinstance(q,str) and len(q)>=min_chars and q in s)
        def answer(quote, **kw):
            data = dict(is_ad=True, reason='招募并邀约联系', message_is_ad=True,
                        profile_is_ad=False, combined_is_ad=False, message_evidence=quote)
            data.update(kw)
            return 200, {'choices':[{'message':{'content':json.dumps(data)}}]}
        bad = answer('拼接的原文 <fake>')
        good = answer('想接这类活的联系这里')
        for replies, count, has_issues in [([bad, good],2,False), ([bad]*4,3,True),
                                            ([answer('',status='unknown')]*4,3,True),
                                            ([answer('',is_ad=False,message_is_ad=False)],1,False)]:
            report = {}
            _, calls, ns = await self.run_call(replies, dict(review_check=check, report=report),source)
            self.assertEqual(len(calls),count)
            self.assertEqual(report['attempts'],count)
            self.assertEqual(bool(report['issues']),has_issues)
            if count>1:
                second = ns['BODIES'][1]['messages']
                self.assertIn('上一轮未通过',second[0]['content'])
                self.assertNotIn('<fake>',second[0]['content'])
                self.assertEqual(second[1]['content'],source)

    async def test_three_field_analysis_schema_is_accepted(self):
        # 三字段审核不含 is_ad，旧版 ai_json 会把它当成无效响应丢弃。
        import analysis_record
        body = {'name_is_ad': False, 'bio_is_ad': True, 'bio_evidence': '群发器破解版',
                'text_is_ad': False, 'reason': 'synthetic'}
        ok = {'choices': [{'message': {'content': json.dumps(body, ensure_ascii=False)}}]}
        result, calls, ns = await self.run_call([(200, ok)],
                                                {'accept': analysis_record.ai_response_ok,
                                                 'stage': 'analysis_record'})
        self.assertEqual(result, body)
        self.assertEqual(len(calls), 1)
        self.assertFalse(ns['review_uncertain'].get())

    async def test_unsolicited_analysis_shape_is_still_rejected(self):
        import analysis_record
        ok = {'choices': [{'message': {'content': json.dumps({'理由': '没有判定字段'})}}]}
        result, calls, ns = await self.run_call([(200, ok)] * 3,
                                                {'accept': analysis_record.ai_response_ok})
        self.assertIsNone(result)
        self.assertEqual(len(calls), 3)

    async def test_image_parts_are_forwarded_verbatim(self):
        # 图片审核把 content 换成多模态列表，chat/completions 必须原样透传。
        import image_review
        body = {'choices': [{'message': {'content': json.dumps({'is_ad': False, 'image_text': ''})}}]}
        parts = image_review.content_parts(b'\xff\xd8fake')
        result, calls, ns = await self.run_call(
            [(200, body)], {'accept': image_review.verdict_ok, 'stage': 'image'},
            user_content=parts)
        self.assertIs(result['is_ad'], False)
        sent = ns['BODIES'][0]['messages'][-1]['content']
        self.assertEqual([part['type'] for part in sent], ['text', 'image_url'])
        self.assertTrue(sent[1]['image_url']['url'].startswith('data:image/jpeg;base64,'))
        self.assertIn('image_text', sent[0]['text'])

    async def test_safety_does_not_bypass_filter(self):
        result, calls, ns = await self.run_call([(200, {'choices': [{'finish_reason': 'content_filter'}]})])
        self.assertIsNone(result)
        self.assertEqual(len(calls), 1)
        self.assertTrue(ns['review_uncertain'].get())

    def test_chat_completion_removed_but_ad_review_retained(self):
        tree = ast.parse(Path('app.py').read_text())
        names = {n.name for n in tree.body if isinstance(n, ast.AsyncFunctionDef)}
        self.assertNotIn('ai_chat_completion', names)
        self.assertIn('ai_json', names)

    async def test_settings_endpoint_auth_validation_and_save(self):
        class Request:
            def __init__(self, order):
                self.order = order
            async def json(self):
                return {'order': self.order}
        cfg = configuration()
        saved = []
        ns = dict(config=cfg, web=web, is_authed=lambda r: False, validate_order=validate_order,
                  ai_failover=Failover(), save_config=lambda c: saved.append(dict(c)),
                  logger=logging.getLogger('test'))
        tree = ast.parse(Path('app.py').read_text())
        func = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'handle_ai_failover')
        exec(compile(ast.Module(body=[func], type_ignores=[]), 'app.py', 'exec'), ns)
        call = ns['handle_ai_failover']
        self.assertEqual((await call(Request(['c', 'b']))).status, 401)
        ns['is_authed'] = lambda r: True
        self.assertEqual((await call(Request(['a', 'a']))).status, 400)
        self.assertFalse(saved)
        response = await call(Request(['c', 'b', 'a']))
        self.assertEqual(response.status, 200)
        self.assertEqual(cfg['ai_model'], 'model-c')
        self.assertEqual(saved[0]['ai_fallback_order'], ['c', 'b', 'a'])
        self.assertNotIn('test-c', response.text)


if __name__ == '__main__':
    unittest.main()
