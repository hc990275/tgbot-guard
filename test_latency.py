"""Isolated regression checks; no Telegram or upstream requests."""
import ast
import asyncio
import json
import re
import time
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from ad_rules import safe_search


source = Path(__file__).with_name('app.py').read_text()
names = {'profile_review_trigger', 'evaluate_text', 'evaluate_message_context',
         'has_high_risk_profile_context',
         'valid_ad_evidence', 'get_ai_http_client', 'close_ai_http_client'}
module = ast.Module(body=[n for n in ast.parse(source).body
                         if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                         and n.name in names], type_ignores=[])


class LatencyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []
        self.answers = []
        async def ai(*args, **kwargs):
            self.calls.append((args, kwargs))
            return self.answers.pop(0)
        self.ns = dict(time=time, re=re, json=json, PROFILE_IDENTITIES={},
                       safe_search=safe_search, normalize_cn=lambda text: re.sub(r'\s+', '', text),
                       evaluate_profile=AsyncMock(return_value=(False, '')),
                       needs_profile_context=lambda t: '预约' in t,
                       ai_json=ai, is_true=lambda v: v is True,
                       explicit_solicitation=lambda t: '',
                       check_fast_ad_patterns=lambda *a, **k: (False, ''),
                       local_hit=lambda t: '', squash=lambda t: re.sub(r'\s+', '', t),
                       TEXT_PROMPT='审核正文', bio_cache={}, PROFILE_TTL=300,
                       review_uncertain=SimpleNamespace(set=lambda v: None),
                       logger=SimpleNamespace(info=lambda *a: None), ai_http_client=None,
                       ROUTER_PROMPT='你是资料补查路由器。',
                       mark_review_failure=lambda *args: None)
        exec(compile(module, '<isolated>', 'exec'), self.ns)
        self.user = SimpleNamespace(id=1, full_name='普通昵称', username='tester')

    async def test_normal_message_one_call(self):
        self.answers = [dict(is_ad=False, reason='普通聊天', needs_profile=False)]
        route = {}
        result = await self.ns['evaluate_text']('今天天气不错', routing=route)
        self.assertFalse(result[0])
        result = await self.ns['evaluate_message_context'](None, self.user, '今天天气不错', routing=route)
        self.assertEqual(result, (False, '', 'not_checked'))
        self.assertEqual(len(self.calls), 1)

    async def test_missing_or_wrong_route_falls_back(self):
        for route in ({}, {'needs_profile': 'false'}):
            self.answers = [dict(is_ad=False, reason='补查', needs_profile=True)]
            self.assertTrue(await self.ns['profile_review_trigger'](self.user, '普通消息', routing=route))
        self.assertEqual(len(self.calls), 2)

    async def test_forced_triggers_override_negative_route(self):
        trigger = self.ns['profile_review_trigger']
        await trigger(self.user, '普通消息', routing={'needs_profile': False})
        self.user.full_name = '改名'
        self.assertTrue(await trigger(self.user, '普通消息', routing={'needs_profile': False}))
        self.assertTrue(await trigger(self.user, '预约', routing={'needs_profile': False}))
        self.assertEqual(self.calls, [])

    async def test_combined_review_requires_current_evidence(self):
        self.ns['bio_cache'][1] = ('联系我预约课程', time.time())
        self.answers = [dict(is_ad=True, reason='招揽', evidence='联系我预约课程', current_evidence='不存在')]
        result = await self.ns['evaluate_message_context'](None, self.user, '普通消息', routing={'needs_profile': True})
        self.assertFalse(result[0])
        self.assertEqual(result[2], 'unknown')

    async def test_text_evidence_still_required(self):
        self.answers = [dict(is_ad=True, reason='广告', evidence='不存在', needs_profile=False)]
        self.assertFalse((await self.ns['evaluate_text']('正常讨论', routing={}))[0])

    async def test_pool_reuse_and_close(self):
        class Client:
            is_closed = False
            def __init__(self, **kwargs): pass
            async def aclose(self): self.is_closed = True
        self.ns['httpx'] = SimpleNamespace(AsyncClient=Client, Limits=lambda **k: k)
        first = self.ns['get_ai_http_client']()
        self.assertIs(first, self.ns['get_ai_http_client']())
        await self.ns['close_ai_http_client']()
        self.assertTrue(first.is_closed)
        self.assertIsNot(first, self.ns['get_ai_http_client']())
        await self.ns['close_ai_http_client']()


if __name__ == '__main__':
    unittest.main()
