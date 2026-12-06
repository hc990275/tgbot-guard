"""回复消息 /check 时检查本次发言是否为广告。"""
import ast
from contextvars import ContextVar
import unittest
import re
import unicodedata
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def load_check():
    nodes = [n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef)
             and n.name in ('check_specific_message', '_check_message_body')]
    ns = {
        'extract_full_message_text': lambda m: (m.get('text', ''), []),
        'rich_message_data': lambda m: (getattr(m,'api_kwargs',None) or {}).get('rich_message',{}),
        'rich_message_block_count': lambda m: len((getattr(m, 'api_kwargs', {}) or {}).get('rich_message', {}).get('blocks', [])),
        'rich_commercial_structure_hint': lambda *a,**k:'',
        'message_review_context': lambda m: (m.get('ctx', '') if isinstance(m,dict) else ''),
        'match_any_rule_library': lambda text='': '命中词库「上押」' if '上押' in (text or '') else '',
        'check_fast_ad_patterns': lambda text, btn_texts=None: (True, '黑产推广特征') if '佛爷' in (text or '') else (False, ''),
        'quoted_promotion_abuse': lambda cur, ctx: '借引用推广' if ctx and '上押' in ctx else '',
        'squash': lambda s: ''.join(str(s).split()),
        'TEXT_PROMPT': 'prompt',
        'config': {'ad_policy': {}},
        'safe_search': lambda pattern,text,flags=0: bool(re.search(pattern,text or '',flags)),
        'evaluate_text': AsyncMock(return_value=(True, 'AI判定违规', None)),
        'review_uncertain': ContextVar('test_review_uncertain', default=False),
        'logger': NS(warning=Mock(), info=Mock(), exception=Mock()),
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<c>', 'exec'), ns)
    return ns


def load_rich_extractors(ns):
    names={'entity_review_text','extract_custom_emoji_ids','rich_message_data','flatten_rich_text',
           'flatten_rich_blocks','extract_rich_message_text','rich_message_block_count',
           'flatten_rich_caption','telegram_field','extract_full_message_text',
           'rich_commercial_structure_hint'}
    nodes=[n for n in TREE.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    ns.update({'logger':NS(warning=Mock(),info=Mock(),exception=Mock()),'re':re,
               'MessageEntity':NS(CUSTOM_EMOJI='custom_emoji'),'unicodedata':unicodedata,'_ZW':{},
               '_PUNCT':re.compile(r'[^\w\u4e00-\u9fff]+'),
               'config':{'ad_policy':{}}, 'safe_search':lambda pattern,text,flags=0:bool(re.search(pattern,text or '',flags)),
               'squash':lambda s: ''.join(str(s or '').split())})
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'<rich-extractors>','exec'),ns)
    return ns


class CheckMessageTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_library_hit(self):
        ns = load_check()
        r = await ns['check_specific_message']({'text': '加我上押日赚8000'})
        self.assertTrue(r['is_ad'])
        self.assertEqual(r['source'], '本地词库/规则')
        self.assertTrue(any('词库' in x for x in r['reasons']))

    async def test_fast_pattern_hit(self):
        ns = load_check()
        r = await ns['check_specific_message']({'text': '佛爷集团只做数据'})
        self.assertTrue(r['is_ad'])
        self.assertTrue(any('黑产' in x for x in r['reasons']))

    async def test_quote_abuse(self):
        ns = load_check()
        r = await ns['check_specific_message']({'text': '@foye9688', 'ctx': '引用；原作者=1：上押88889U'})
        self.assertTrue(r['is_ad'])
        self.assertTrue(any('借引用' in x for x in r['reasons']))

    async def test_ai_fallback(self):
        ns = load_check()
        r = await ns['check_specific_message']({'text': '这是一段正常聊天内容但让AI判'})
        self.assertTrue(r['is_ad'])
        self.assertEqual(r['source'], 'AI 语义审核')
        ns['evaluate_text'].assert_awaited()

    async def test_clean_message(self):
        ns = load_check()
        ns['evaluate_text'] = AsyncMock(return_value=(False, '', None))
        r = await ns['check_specific_message']({'text': '今天天气不错'})
        self.assertFalse(r['is_ad'])

    async def test_empty_content_is_not_claimed_clean_or_sent_to_ai(self):
        ns = load_check()
        ns['evaluate_text'] = AsyncMock(return_value=(False, '', None))
        r = await ns['check_specific_message']({'text': '', 'api_kwargs': {}})
        self.assertFalse(r['checked'])
        self.assertIn('未取得', r['source'])
        ns['evaluate_text'].assert_not_awaited()

    async def test_rich_api_kwargs_body_and_button_are_extracted(self):
        ns = load_rich_extractors(load_check())
        msg=NS(text=None,caption=None,api_kwargs={'rich_message':{'blocks':[
          {'type':'paragraph','text':[{'type':'bold','text':['抖音代刷一单400，速度上人']}]},
          {'type':'buttons','buttons':[{'text':'抖音代刷一单400大洋','url':'https://example.invalid/x'}, {'text':'公群客服','url':'https://example.invalid/y'}, {'text':'无任何风险','url':'https://example.invalid/z'}]}]}},
          entities=(),caption_entities=(),forward_origin=None,forward_from_chat=None,forward_from=None,
          reply_markup=None,contact=None,poll=None,venue=None,message_id=7)
        text, buttons=ns['extract_full_message_text'](msg)
        self.assertIn('抖音代刷一单400', text)
        self.assertGreaterEqual(len(buttons), 3)
        self.assertIn('https://example.invalid/x', text)

    async def test_rich_recursive_list_table_hidden_links_and_button_rows(self):
        ns = load_rich_extractors(load_check())
        rich={'blocks':[
            {'type':'list','items':[{'label':'•','blocks':[{'type':'paragraph','text':[{'type':'bold','text':['单400']},{'type':'url','text':['点击联系'],'url':'https://example.invalid/contact'}]}]}]},
            {'type':'table','cells':[[{'text':['微信']},{'text':[{'type':'mention','text':['客服'],'username':'F3832'}]}]]},
            {'type':'details','summary':['明细'], 'blocks':[{'type':'paragraph','text':['代刷服务']}]},
            {'type':'buttons','buttons':[{'text':['立即联系'], 'url':'https://example.invalid/action'}]}
        ]}
        msg=NS(text=None,caption=None,api_kwargs={'rich_message':rich},entities=(),caption_entities=(),
               forward_origin=None,forward_from_chat=None,forward_from=None,reply_markup=None,
               contact=None,poll=None,venue=None,message_id=9)
        text,buttons=ns['extract_full_message_text'](msg)
        self.assertIn('单400',text)
        self.assertIn('点击联系',text)
        self.assertIn('代刷服务',text)
        self.assertIn('https://example.invalid/contact',text)
        self.assertIn('@F3832', text)
        self.assertTrue(any('https://example.invalid/action' in b for b in buttons))

    async def test_rich_media_captions_table_collage_slideshow_and_map_are_extracted(self):
        ns=load_rich_extractors(load_check())
        msg=NS(text=None,caption=None,api_kwargs={'rich_message':{'blocks':[
            {'type':'photo','caption':{'text':['代刷联系方式 @service42'],'credit':['按单400']},
             'photo':[{'file_id':'synthetic'}]},
            {'type':'table','caption':['报价表'], 'cells':[[{'text':['一单400']}]]},
            {'type':'collage','caption':{'text':['联系客服']},'blocks':[
                {'type':'document','caption':{'text':['合作方案.pdf']},'document':{'file_name':'合作方案.pdf'}}]},
            {'type':'slideshow','blocks':[{'type':'video','caption':{'text':['进群咨询']} ,'video':{}}]},
            {'type':'map','caption':{'text':['线下门店地址'],'credit':['立即联系']},'location':{}}
        ]}}, entities=(),caption_entities=(),forward_origin=None,forward_from_chat=None,
            forward_from=None,reply_markup=None,contact=None,poll=None,venue=None,message_id=15)
        text,_=ns['extract_full_message_text'](msg)
        for expected in ('代刷联系方式','按单400','报价表','一单400','合作方案.pdf',
                         '联系客服','进群咨询','线下门店地址','立即联系'):
            self.assertIn(expected,text)

    async def test_checklist_and_new_poll_fields_are_in_review_text(self):
        ns=load_rich_extractors(load_check())
        checklist={'title':'代理招募','title_entities':[],
                   'tasks':[{'text':'加入代理群','text_entities':[
                       {'type':'text_link','url':'https://example.invalid/checklist'}]}]}
        option=NS(text='联系客服',api_kwargs={})
        poll=NS(question='刷量报价？',options=[option],api_kwargs={
            'description':'一单400详情','description_entities':[NS(type='text_link',url='https://example.invalid/poll')],
            'media':{'link':{'url':'https://example.invalid/choice'}}})
        msg=NS(text=None,caption=None,api_kwargs={'checklist':checklist},entities=(),caption_entities=(),
               forward_origin=None,forward_from_chat=None,forward_from=None,reply_markup=None,
               contact=None,poll=poll,venue=None,message_id=16)
        text,_=ns['extract_full_message_text'](msg)
        for expected in ('代理招募','加入代理群','https://example.invalid/checklist',
                         '刷量报价？','联系客服','一单400详情',
                         'https://example.invalid/poll','https://example.invalid/choice'):
            self.assertIn(expected,text)

    async def test_rich_structure_unreadable_is_review_unknown_not_clean(self):
        ns=load_rich_extractors(load_check())
        msg=NS(message_id=10,text=None,caption=None,api_kwargs={'rich_message':{'blocks':[{'type':'unknown'}]}},
               entities=(),caption_entities=(),reply_to_message=None,external_reply=None,quote=None)
        ns['message_review_context']=lambda m:''
        result=await ns['check_specific_message'](msg)
        self.assertFalse(result['checked'])
        self.assertIn('未取得',result['source'])
        ns['evaluate_text'].assert_not_awaited()

    async def test_rich_message_ai_sees_buttons_and_accepts_button_evidence(self):
        ns=load_rich_extractors(load_check())
        ns['message_review_context']=lambda m:''
        msg=NS(text=None,caption=None,api_kwargs={'rich_message':{'blocks':[
          {'type':'paragraph','text':['抖音代刷一单400，速度上人']},
          {'type':'buttons','buttons':[{'text':'抖音代刷一单400大洋','url':'https://example.invalid/x'}, {'text':'小白可做','url':'https://example.invalid/y'}, {'text':'新手可带','url':'https://example.invalid/z'}, {'text':'无任何风险','url':'https://example.invalid/w'}]}]}},
          entities=(),caption_entities=(),forward_origin=None,forward_from_chat=None,forward_from=None,
          reply_markup=None,contact=None,poll=None,venue=None,message_id=8)
        async def evaluator(text, **kwargs):
            self.assertIn('抖音代刷一单400大洋', text)
            self.assertIn('https://example.invalid/x', text)
            return True, 'AI判定：按钮和正文共同构成代刷招揽', None
        ns['evaluate_text'] = AsyncMock(side_effect=evaluator)
        r = await ns['check_specific_message'](msg)
        self.assertTrue(r['checked'])
        self.assertTrue(r['is_ad'])
        self.assertEqual(r['source'],'AI 语义审核')
        ns['evaluate_text'].assert_awaited_once()

    async def test_rich_evidence_can_be_quoted_from_button_label(self):
        ns=load_rich_extractors(load_check())
        ns['message_review_context']=lambda m:''
        msg=NS(message_id=11,text=None,caption=None,api_kwargs={'rich_message':{'blocks':[
            {'type':'paragraph','text':['点按钮了解服务']},
            {'type':'buttons','buttons':[{'text':'抖音代刷一单400大洋','url':'https://example.invalid/a'},
                                         {'text':'小白可做','url':'https://example.invalid/b'},
                                         {'text':'新手可带','url':'https://example.invalid/c'}]}]}},
            entities=(),caption_entities=(),forward_origin=None,forward_from_chat=None,forward_from=None,
            reply_markup=None,contact=None,poll=None,venue=None,quote=None,reply_to_message=None,external_reply=None)
        async def evaluator(text,**kwargs):
            return True,'按钮配合正文主动招揽',''
        ns['evaluate_text']=AsyncMock(side_effect=evaluator)
        result=await ns['check_specific_message'](msg)
        self.assertTrue(result['checked'])
        self.assertTrue(result['is_ad'])
        ns['evaluate_text'].assert_awaited_once()

    async def test_rich_sales_structure_gets_review_even_if_ai_says_clean(self):
        ns=load_rich_extractors(load_check())
        ns['message_review_context']=lambda m:''
        msg=NS(message_id=13,text=None,caption=None,api_kwargs={'rich_message':{'blocks':[
            {'type':'paragraph','text':['抖音代刷一单400，速度上人']},
            {'type':'buttons','buttons':[{'text':'抖音代刷一单400大洋','url':'https://example.invalid/a'},
                                         {'text':'小白可做','url':'https://example.invalid/b'},
                                         {'text':'新手可带','url':'https://example.invalid/c'},
                                         {'text':'公群客服','url':'https://example.invalid/d'},
                                         {'text':'无任何风险','url':'https://example.invalid/e'}]}]}},
            entities=(),caption_entities=(),forward_origin=None,forward_from_chat=None,forward_from=None,
            reply_markup=None,contact=None,poll=None,venue=None,quote=None,reply_to_message=None,external_reply=None)
        async def clean_ai(text,**kwargs): return False,'',None
        ns['evaluate_text']=AsyncMock(side_effect=clean_ai)
        result=await ns['check_specific_message'](msg)
        self.assertTrue(result['checked'])
        self.assertFalse(result['is_ad'])
        self.assertTrue(result['needs_review'])
        self.assertIn('富文本结构风险',result['reasons'][0])

    async def test_unreadable_rich_message_becomes_temporary_review_reason(self):
        node=next(n for n in TREE.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='tg_message_handler')
        source=ast.unparse(node)
        self.assertIn('if rich_unreadable:',source)
        self.assertIn('转临时限制与人工复核',source)
        self.assertIn('is_direct = bool(lib_hit or quote_is_direct)',source)
        self.assertNotIn('direct_ban=rich_unreadable',source)
        assignments=[n for n in ast.walk(node) if isinstance(n,ast.Assign)]
        rich_present=next(n for n in assignments if any(isinstance(t,ast.Name) and t.id=='rich_present'
                                                        for t in n.targets))
        unreadable=next(n for n in assignments if any(isinstance(t,ast.Name) and t.id=='rich_unreadable'
                                                      for t in n.targets))
        self.assertLess(rich_present.lineno,unreadable.lineno)

    async def test_rich_sales_structure_not_added_for_discussion_or_quote_context(self):
        ns=load_rich_extractors(load_check())
        ns['message_review_context']=lambda m:''
        msg=NS(message_id=14,text=None,caption=None,api_kwargs={'rich_message':{'blocks':[
            {'type':'paragraph','text':['抖音代刷一单400，速度上人']},
            {'type':'buttons','buttons':[{'text':'抖音代刷一单400大洋','url':'https://example.invalid/a'},
                                         {'text':'小白可做','url':'https://example.invalid/b'},
                                         {'text':'新手可带','url':'https://example.invalid/c'},
                                         {'text':'公群客服','url':'https://example.invalid/d'}]}]}},
            entities=(),caption_entities=(),forward_origin=None,forward_from_chat=None,forward_from=None,
            reply_markup=None,contact=None,poll=None,venue=None,quote=None,reply_to_message=None,external_reply=None)
        ns['config']['ad_policy']={'discussion':'代刷'}
        ns['evaluate_text']=AsyncMock(return_value=(False,'',None))
        result=await ns['check_specific_message'](msg)
        self.assertTrue(result['checked'])
        self.assertFalse(result['needs_review'])

    async def test_exact_screenshot_sales_pattern_is_narrow_review_signal(self):
        ns=load_rich_extractors(load_check())
        ns.update({'safe_search':lambda p,t,flags=0:bool(re.search(p,t or '',flags)),
                   'config':{'ad_policy':{}},'squash':lambda s:re.sub(r'[^\w\u4e00-\u9fff]+','',str(s or ''))})
        fn_node=next(n for n in TREE.body if isinstance(n,ast.FunctionDef) and n.name=='rich_commercial_structure_hint')
        exec(compile(ast.Module(body=[fn_node],type_ignores=[]),'<risk-pattern>','exec'),ns)
        body=('抖音代刷一单400，速度上人。抖音看看直播就能挣钱。'
              '一单400起，一单一结，上不起封顶。公群客服 F3832')
        buttons=['抖音代刷一单400大洋','小白可做','新手可带','无任何风险',
                 '一单400速刷A','一单400速刷B','一单400速刷C']
        hint=ns['rich_commercial_structure_hint'](body,buttons,is_rich=True,source_context='')
        self.assertIn('按单/按次报价',hint)
        self.assertEqual(ns['rich_commercial_structure_hint'](body,buttons,is_rich=False,source_context=''),'')

    def test_rich_signal_does_not_directly_select_permanent_ban(self):
        node=next(n for n in TREE.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='tg_message_handler')
        source=ast.unparse(node)
        self.assertIn('rich_structure_review',source)
        self.assertIn("direct_ban=is_direct",source)
        self.assertNotIn('direct_ban=rich_structure_review',source)

    async def test_rich_verdict_ai_failure_is_incomplete_not_clean(self):
        ns=load_rich_extractors(load_check())
        ns['message_review_context']=lambda m:''
        msg=NS(message_id=12,text=None,caption=None,api_kwargs={'rich_message':{'blocks':[
            {'type':'paragraph','text':['富文本商品介绍']}] }}, entities=(),caption_entities=(),
            forward_origin=None,forward_from_chat=None,forward_from=None,reply_markup=None,
            contact=None,poll=None,venue=None,quote=None,reply_to_message=None,external_reply=None)
        async def unknown_review(*args,**kwargs):
            ns['review_uncertain'].set(True)
            return False,'',None
        ns['evaluate_text']=AsyncMock(side_effect=unknown_review)
        result=await ns['check_specific_message'](msg)
        self.assertFalse(result['checked'])
        self.assertEqual(result['source'],'AI 审核未完成或结果不确定')

    async def test_rich_button_review_guidance_reaches_ai_without_profile_routing(self):
        names={'evaluate_text','rich_commercial_structure_hint','squash','norm'}
        nodes=[n for n in TREE.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
        captured={}
        async def fake_ai(system,user_content,**kwargs):
            captured['system']=system
            captured['user']=user_content
            return {'is_ad':False,'reason':''}
        ns={'explicit_solicitation':lambda text:'','check_fast_ad_patterns':lambda *a,**k:(False,''),
            'local_hit':lambda text:'','TEXT_PROMPT':'review','squash':lambda s:''.join(str(s).split()),
            'safe_search':lambda p,t,flags=0:bool(re.search(p,t,flags)),'re':re,'ai_json':fake_ai,
            'review_uncertain':ContextVar('rich_eval_uncertain',default=False),
            'config':{},
            'is_true':lambda x:x is True,'valid_ad_evidence':lambda evidence,source,min_chars=4:bool(evidence and evidence in source),
            'auto_learn_phrase':Mock(),'auto_learn_ad_keyword':Mock(),'time':__import__('time'),
            'AI_TRACE':NS(set=lambda x:None)}
        ns['_PUNCT']=re.compile(r'[^\w\u4e00-\u9fff]+'); ns['_ZW']={}; ns['unicodedata']=unicodedata
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'<eval-rich>','exec'),ns)
        buttons=['抖音代刷一单400大洋 URL_A','小白可做 URL_B','新手可带 URL_C','无任何风险 URL_D']
        await ns['evaluate_text']('抖音代刷一单400，速度上人',btn_texts=buttons)
        self.assertIn('位于富文本块/表格/按钮区',captured['user'])
        self.assertIn('按单价格/收益承诺+客服链接',captured['user'])
        self.assertIn('抖音代刷一单400大洋',captured['user'])
        self.assertIn('URL_A',captured['user'])
