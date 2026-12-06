"""Offline tests for per-provider API type selection (Chat Completions vs Responses)."""
import asyncio
import ast
import types
import unittest
from pathlib import Path

APP = Path('app.py')


def load_functions(*names):
    """Load plain functions from app.py without importing its runtime dependencies."""
    tree = ast.parse(APP.read_text())
    body = [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    namespace = {}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'app.py', 'exec'), namespace)
    return namespace


def provider(api_type=None, **extra):
    data = {'id': 'p1', 'name': 'fixture', 'base_url': 'https://upstream.example/v1',
            'model': 'fixture-model', 'api_key': 'fictional-key'}
    if api_type is not None:
        data['api_type'] = api_type
    data.update(extra)
    return data


class ApiTypeUnitTests(unittest.TestCase):
    def setUp(self):
        self.ns = load_functions('ai_api_type', 'normalize_reasoning_effort',
                                 'ai_reasoning_effort', 'build_ai_request', 'parse_ai_content',
                                 'ai_request_timeout')
        self.ns.update(config={'ai_timeout': 20})

    def test_reasoning_effort_normalization(self):
        normalize = self.ns['normalize_reasoning_effort']
        for value in ('', None, 'none', 'default', 'auto', '  '):
            self.assertEqual(normalize(value), '')
        for value in ('minimal', 'low', 'medium', 'high', ' HIGH '):
            self.assertEqual(normalize(value), value.strip().lower())
        with self.assertRaises(ValueError):
            normalize('extreme')
        self.assertEqual(self.ns['ai_reasoning_effort']({'reasoning_effort': 'extreme'}), '')
        self.assertEqual(self.ns['ai_reasoning_effort']({}), '')

    def test_reasoning_effort_in_chat_request(self):
        api_type, url, payload = self.ns['build_ai_request'](
            provider('chat', reasoning_effort='high'), [{'role': 'user', 'content': 'u'}])
        self.assertEqual(url, 'https://upstream.example/v1/chat/completions')
        self.assertEqual(payload['reasoning_effort'], 'high')
        self.assertNotIn('temperature', payload)

    def test_reasoning_effort_in_responses_request(self):
        api_type, url, payload = self.ns['build_ai_request'](
            provider('responses', reasoning_effort='medium'), [{'role': 'user', 'content': 'u'}])
        self.assertEqual(url, 'https://upstream.example/v1/responses')
        self.assertEqual(payload['reasoning'], {'effort': 'medium'})
        self.assertNotIn('temperature', payload)

    def test_explicit_empty_effort_overrides_provider(self):
        _, _, payload = self.ns['build_ai_request'](
            provider('chat', reasoning_effort='high'), [{'role': 'user', 'content': 'u'}],
            reasoning_effort='')
        self.assertNotIn('reasoning_effort', payload)
        self.assertEqual(payload['temperature'], 0)

    def test_review_timeout_widens_only_with_reasoning_effort(self):
        helper = self.ns['ai_request_timeout']
        self.assertEqual(helper({'reasoning_effort': ''}), 20.0)
        self.assertEqual(helper({}), 20.0)
        self.assertEqual(helper({'reasoning_effort': 'minimal'}), 45.0)
        self.assertEqual(helper({'reasoning_effort': 'high'}), 45.0)
        self.ns['config']['ai_timeout'] = 60
        self.assertEqual(helper({'reasoning_effort': 'high'}), 60.0)

    def test_api_type_defaults_and_normalizes(self):
        ai_api_type = self.ns['ai_api_type']
        self.assertEqual(ai_api_type({}), 'chat')
        self.assertEqual(ai_api_type({'api_type': 'chat'}), 'chat')
        for value in ('responses', 'Responses', ' response ', 'resp'):
            self.assertEqual(ai_api_type({'api_type': value}), 'responses')
        self.assertEqual(ai_api_type({'api_type': 'unknown'}), 'chat')

    def test_chat_request_shape(self):
        messages = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'u'}]
        api_type, url, payload = self.ns['build_ai_request'](provider('chat'), messages)
        self.assertEqual(api_type, 'chat')
        self.assertEqual(url, 'https://upstream.example/v1/chat/completions')
        self.assertEqual(payload['messages'], messages)
        self.assertEqual(payload['model'], 'fixture-model')
        self.assertEqual(payload['temperature'], 0)
        self.assertNotIn('max_tokens', payload)
        self.assertNotIn('previous_response_id', payload)

    def test_responses_request_shape_and_no_history_reuse(self):
        messages = [{'role': 'system', 'content': 's'}, {'role': 'user', 'content': 'u'}]
        api_type, url, payload = self.ns['build_ai_request'](
            provider('responses'), messages, max_tokens=16)
        self.assertEqual(api_type, 'responses')
        self.assertEqual(url, 'https://upstream.example/v1/responses')
        self.assertNotIn('messages', payload)
        self.assertNotIn('previous_response_id', payload)
        self.assertEqual(payload['temperature'], 0)
        self.assertEqual(payload['max_output_tokens'], 16)
        self.assertEqual(payload['input'], [
            {'role': 'system', 'content': [{'type': 'input_text', 'text': 's'}]},
            {'role': 'user', 'content': [{'type': 'input_text', 'text': 'u'}]},
        ])

    def test_parse_chat_content(self):
        parse = self.ns['parse_ai_content']
        data = {'choices': [{'message': {'content': '{"is_ad": false}'}}]}
        self.assertEqual(parse(data, 'chat'), '{"is_ad": false}')
        self.assertEqual(parse({'choices': []}, 'chat'), '')
        self.assertEqual(parse({}, 'chat'), '')

    def test_parse_responses_content(self):
        parse = self.ns['parse_ai_content']
        self.assertEqual(parse({'output_text': 'direct'}, 'responses'), 'direct')
        data = {'output': [
            {'type': 'message', 'content': [{'type': 'output_text', 'text': 'first'}]},
            {'type': 'message', 'content': [{'type': 'output_text', 'text': 'second'}]},
        ]}
        self.assertEqual(parse(data, 'responses'), 'first\nsecond')
        self.assertEqual(parse({'output': []}, 'responses'), '')


class FakeResponse:
    status = 200

    async def json(self):
        return {'output_text': 'pong'}

    async def text(self):
        return ''


class FakePost:
    def __init__(self, captured, url, kwargs):
        self.captured = captured
        self.url = url
        self.kwargs = kwargs

    async def __aenter__(self):
        self.captured.append((self.url, self.kwargs.get('json')))
        return FakeResponse()

    async def __aexit__(self, *args):
        return False


class FakeSession:
    def __init__(self, *args, **kwargs):
        self.captured = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def post(self, url, **kwargs):
        return FakePost(self.captured, url, kwargs)


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    def build_namespace(self, config, post_error=None):
        captured = []
        timeouts = []

        class Session(FakeSession):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.captured = captured

            def post(self, url, **kwargs):
                if post_error is not None:
                    raise post_error
                return FakePost(captured, url, kwargs)

        fake_aiohttp = types.SimpleNamespace(
            ClientTimeout=lambda **kwargs: timeouts.append(kwargs) or None,
            ClientSession=Session)
        fake_web = types.SimpleNamespace(
            json_response=lambda payload, status=200: types.SimpleNamespace(
                payload=payload, status=status))
        ns = load_functions('ai_api_type', 'normalize_reasoning_effort',
                            'ai_reasoning_effort', 'build_ai_request', 'parse_ai_content',
                            'handle_test_ai', 'handle_save_provider')
        ns.update(config=config, aiohttp=fake_aiohttp, web=fake_web,
                  is_authed=lambda request: True, time=types.SimpleNamespace(time=lambda: 0.0),
                  llm_headers=lambda headers, provider=None: headers,
                  validate_profile=lambda value, inherit=False: value or 'inherit',
                  public_provider=lambda p: {k: v for k, v in p.items() if k != 'api_key'},
                  save_bot_config_json=lambda: None, save_config=lambda cfg: None,
                  asyncio=asyncio)
        ns['timeouts'] = timeouts
        return ns, captured

    async def test_test_endpoint_uses_responses_when_selected(self):
        cfg = {'ai_providers': [provider('chat')], 'active_provider_id': 'p1',
               'ai_base_url': 'https://upstream.example/v1', 'ai_api_key': 'fictional-key',
               'ai_model': 'fixture-model'}

        class Request:
            async def json(self):
                return {'provider_id': 'p1', 'api_type': 'responses'}

        ns, captured = self.build_namespace(cfg)
        response = await ns['handle_test_ai'](Request())
        self.assertEqual(response.status, 200)
        self.assertEqual(response.payload['api_type'], 'responses')
        self.assertEqual(len(captured), 1)
        url, payload = captured[0]
        self.assertTrue(url.endswith('/responses'))
        self.assertIn('input', payload)
        self.assertNotIn('previous_response_id', payload)

    async def test_test_endpoint_falls_back_to_provider_api_type(self):
        cfg = {'ai_providers': [provider('responses')], 'active_provider_id': 'p1',
               'ai_base_url': 'https://upstream.example/v1', 'ai_api_key': 'fictional-key',
               'ai_model': 'fixture-model'}

        class Request:
            async def json(self):
                return {'provider_id': 'p1'}

        ns, captured = self.build_namespace(cfg)
        response = await ns['handle_test_ai'](Request())
        self.assertEqual(response.status, 200)
        self.assertTrue(captured[0][0].endswith('/responses'))

    async def test_save_provider_persists_api_type_and_defaults_to_chat(self):
        cfg = {'ai_providers': [provider('chat')], 'active_provider_id': 'p1',
               'ai_base_url': 'https://upstream.example/v1', 'ai_api_key': 'fictional-key',
               'ai_model': 'fixture-model'}

        class Request:
            def __init__(self, data):
                self.data = data

            async def json(self):
                return self.data

        ns, _ = self.build_namespace(cfg)
        response = await ns['handle_save_provider'](Request(
            {'id': 'p1', 'name': 'fixture', 'base_url': 'https://upstream.example/v1',
             'model': 'fixture-model', 'api_type': 'responses'}))
        self.assertEqual(response.status, 200)
        self.assertEqual(cfg['ai_providers'][0]['api_type'], 'responses')
        self.assertNotIn('api_key', response.payload['providers'][0])

        response = await ns['handle_save_provider'](Request(
            {'id': 'p1', 'name': 'fixture', 'base_url': 'https://upstream.example/v1',
             'model': 'fixture-model'}))
        self.assertEqual(response.status, 200)
        self.assertEqual(cfg['ai_providers'][0]['api_type'], 'chat')

    async def test_save_provider_persists_and_validates_reasoning_effort(self):
        cfg = {'ai_providers': [provider('chat')], 'active_provider_id': 'p1',
               'ai_base_url': 'https://upstream.example/v1', 'ai_api_key': 'fictional-key',
               'ai_model': 'fixture-model'}

        class Request:
            def __init__(self, data):
                self.data = data

            async def json(self):
                return self.data

        ns, _ = self.build_namespace(cfg)
        base = {'id': 'p1', 'name': 'fixture', 'base_url': 'https://upstream.example/v1',
                'model': 'fixture-model'}
        response = await ns['handle_save_provider'](Request({**base, 'reasoning_effort': 'high'}))
        self.assertEqual(response.status, 200)
        self.assertEqual(cfg['ai_providers'][0]['reasoning_effort'], 'high')

        response = await ns['handle_save_provider'](Request({**base, 'reasoning_effort': 'extreme'}))
        self.assertEqual(response.status, 400)
        self.assertEqual(cfg['ai_providers'][0]['reasoning_effort'], 'high')

        response = await ns['handle_save_provider'](Request({**base, 'reasoning_effort': ''}))
        self.assertEqual(response.status, 200)
        self.assertEqual(cfg['ai_providers'][0]['reasoning_effort'], '')

    async def test_test_endpoint_sends_reasoning_effort(self):
        cfg = {'ai_providers': [provider('responses', reasoning_effort='low')],
               'active_provider_id': 'p1', 'ai_base_url': 'https://upstream.example/v1',
               'ai_api_key': 'fictional-key', 'ai_model': 'fixture-model'}

        class Request:
            async def json(self):
                return {'provider_id': 'p1', 'reasoning_effort': 'high'}

        ns, captured = self.build_namespace(cfg)
        response = await ns['handle_test_ai'](Request())
        self.assertEqual(response.status, 200)
        self.assertEqual(response.payload['reasoning_effort'], 'high')
        url, payload = captured[0]
        self.assertEqual(payload['reasoning'], {'effort': 'high'})
        self.assertNotIn('temperature', payload)

    async def test_test_endpoint_allows_slow_reasoning_responses(self):
        cfg = {'ai_providers': [provider('responses')], 'active_provider_id': 'p1',
               'ai_base_url': 'https://upstream.example/v1', 'ai_api_key': 'fictional-key',
               'ai_model': 'fixture-model', 'ai_timeout': 20}

        class Request:
            async def json(self):
                return {'provider_id': 'p1', 'reasoning_effort': 'minimal'}

        ns, _ = self.build_namespace(cfg)
        await ns['handle_test_ai'](Request())
        self.assertTrue(ns['timeouts'])
        self.assertGreaterEqual(ns['timeouts'][0]['total'], 30)

    async def test_test_endpoint_reports_timeout_without_empty_message(self):
        cfg = {'ai_providers': [provider('responses')], 'active_provider_id': 'p1',
               'ai_base_url': 'https://upstream.example/v1', 'ai_api_key': 'fictional-key',
               'ai_model': 'fixture-model', 'ai_timeout': 20}

        class Request:
            async def json(self):
                return {'provider_id': 'p1', 'reasoning_effort': 'minimal'}

        ns, _ = self.build_namespace(cfg, post_error=asyncio.TimeoutError())
        response = await ns['handle_test_ai'](Request())
        self.assertEqual(response.status, 200)
        self.assertFalse(response.payload['ok'])
        self.assertIn('秒未返回', response.payload['error'])
        self.assertNotEqual(response.payload['error'].strip(), '请求异常:')

    async def test_test_endpoint_names_empty_exception_type(self):
        cfg = {'ai_providers': [provider('responses')], 'active_provider_id': 'p1',
               'ai_base_url': 'https://upstream.example/v1', 'ai_api_key': 'fictional-key',
               'ai_model': 'fixture-model', 'ai_timeout': 20}

        class Request:
            async def json(self):
                return {'provider_id': 'p1'}

        ns, _ = self.build_namespace(cfg, post_error=RuntimeError())
        response = await ns['handle_test_ai'](Request())
        self.assertEqual(response.payload['error'], '请求异常: RuntimeError')


if __name__ == '__main__':
    unittest.main()
