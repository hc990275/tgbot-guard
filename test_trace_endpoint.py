import ast,asyncio,json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import unittest

class TraceEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_auth_validation_missing_and_windows(self):
        from aiohttp import web
        tree=ast.parse(Path(__file__).with_name('app.py').read_text())
        fn=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='handle_business_health')
        store=NS(detail=Mock(return_value=None),health=Mock(return_value={'windows':{}}))
        ns=dict(is_authed=lambda r:False,web=web,re=__import__('re'),trace_store=store,bot_app=None)
        exec(compile(ast.Module(body=[fn],type_ignores=[]),'<endpoint>','exec'),ns)
        self.assertEqual((await ns['handle_business_health'](NS(query={}))).status,401);store.health.assert_not_called()
        ns['is_authed']=lambda r:True
        self.assertEqual((await ns['handle_business_health'](NS(query={'trace':'../x'}))).status,400)
        self.assertEqual((await ns['handle_business_health'](NS(query={'trace':'a'*24}))).status,404)
        result=await ns['handle_business_health'](NS(query={}));self.assertFalse(json.loads(result.text)['polling'])
        self.assertEqual(result.headers['Cache-Control'],'no-store')
