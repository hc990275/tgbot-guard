"""Behaviour tests for consuming #分析 samples; synthetic data, no real model."""
import ast
import html as _html
import json
import re
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import analysis_record

SOURCE = Path(__file__).with_name('app.py').read_text('utf-8')
TREE = ast.parse(SOURCE)


class Stop(Exception):
    pass


def load(ns, *names):
    nodes = [node for node in TREE.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names]
    assert len(nodes) == len(names), (names, [getattr(n, 'name', '?') for n in nodes])
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<analysis-consume>', 'exec'), ns)
    return ns


def validate(evidence, source, min_chars=4):
    if not isinstance(evidence, str) or len("".join(evidence.split())) < min_chars:
        return False
    return "".join(evidence.split()) in "".join(str(source or "").split())


def sample(**overrides):
    data = {
        "record": "manual_submit", "account": "s5_tgbot_guard",
        "chat_id": -1002697986573, "message_id": 1007145, "user_id": 9147964179,
        "full_name": "简介免费群发器", "username": "b_zzyzufbot",
        "bio": "光头强访客机器人：@gtqnbbot", "bio_status": "已读取",
        "entities": [{"type": "mention", "text": "@c043c"}],
        "text": "一手黑U 比例1:3 进了解：@c043c",
        "buttons": ["点击进入了解"], "media_type": "text", "rich_blocks": 0,
        "source": "manual_submit",
    }
    data.update(overrides)
    return data


def wire(data=None):
    return "#分析\n" + json.dumps(data or sample(), ensure_ascii=False)


AI_VIOLATION = {
    "name_is_ad": True, "name_evidence": "简介免费群发器", "name_keyword": "群发器",
    "bio_is_ad": False, "bio_evidence": "", "bio_keyword": "",
    "text_is_ad": True, "text_evidence": "点击进入了解", "text_keyword": "进了解",
    "reason": "fixture recruitment",
}


def fixture(*, ai_data=AI_VIOLATION, name_hit="", bio_hit="", text_hit="",
            sender_id=99, record_chat=True, processed=None):
    ns = dict(
        re=re, time=time, json=json, _html=_html, analysis_record=analysis_record,
        config={'admin_tg_id': 99, 'log_channel': '@log'},
        squash=lambda text: re.sub(r'[\W_]+', '', str(text)),
        save_config=Mock(), atomic_write=Mock(), ROOT=Path('/not-used'),
        learning_log=Mock(), auto_learn_ad_keyword=Mock(return_value=False),
        auto_learn_profile_keyword=Mock(return_value=True), logger=Mock(),
        valid_ad_evidence=validate,
        match_name_keywords=lambda name: name_hit,
        match_bio_keywords=lambda bio: bio_hit,
        local_hit=lambda text: text_hit,
        check_fast_ad_patterns=lambda *a, **kw: (False, ''),
        ai_json=AsyncMock(return_value=ai_data),
        audit_ai_model_label=lambda: 'fixture-model', remember_ai_receipt=Mock(),
        USER_INFO_CACHE={}, BANNED_USERS={},
        blacklist_user=AsyncMock(return_value=True),
        _display_identity=lambda uid, username='', full_name='': (
            full_name or username or str(uid), '@' + username if username else str(uid)),
        user_profile_link=lambda uid, username='', name='': f"<a href='tg://user?id={uid}'>{name}</a>",
        notice_cleanup=NS(is_record_chat=lambda chat: record_chat),
        ApplicationHandlerStop=Stop,
        ANALYSIS_PROCESSED=dict(processed or {}), ANALYSIS_INFLIGHT=set(),
        ANALYSIS_PROCESSED_FILE=Path('/not-used/analysis_processed.json'),
        ANALYSIS_PROCESSED_MAX=5000,
        ANALYSIS_FIELD_LABELS={'name': '昵称', 'bio': '简介', 'text': '正文'},
        ANALYSIS_LIBRARY_FIELD={'name': 'name_keywords', 'bio': 'bio_keywords', 'text': 'keywords'},
        ANALYSIS_RECORD_PROMPT='fixture prompt',
    )
    load(ns, '_analysis_submitter_ids', 'mark_analysis_processed',
         '_clean_analysis_ad_keyword', 'learn_analysis_ad_keyword', 'analysis_library_has',
         'review_analysis_record', 'learn_analysis_findings', 'apply_analysis_record',
         '_analysis_field_line', 'format_analysis_card', '_analysis_reply',
         'handle_analysis_record')
    return ns


def update_for(text=None, sender_id=99):
    msg = NS(text=text or wire(), chat=NS(id=-1002697986573, type='supergroup'),
             from_user=NS(id=sender_id), message_id=5, reply_text=AsyncMock())
    return NS(effective_message=msg), NS(bot=NS(send_message=AsyncMock()))


class PromptTests(unittest.TestCase):
    def test_analysis_prompt_treats_contact_links_and_bots_as_normal_contact(self):
        node = next(n for n in TREE.body if isinstance(n, ast.Assign)
                    and getattr(n.targets[0], 'id', '') == 'ANALYSIS_RECORD_PROMPT')
        prompt = ast.literal_eval(node.value)
        for phrase in ('双向机器人', '客服Bot', '联系机器人', '不能仅因有链接', '拿不准'):
            self.assertIn(phrase, prompt)


class GateTests(unittest.IsolatedAsyncioTestCase):
    async def test_untrusted_sender_is_ignored(self):
        ns = fixture(sender_id=42)
        update, context = update_for(sender_id=42)
        result = await ns['handle_analysis_record'](update, context)
        self.assertIsNone(result)
        ns['ai_json'].assert_not_called()
        update.effective_message.reply_text.assert_not_called()

    async def test_other_chat_is_ignored(self):
        ns = fixture(record_chat=False)
        update, context = update_for()
        await ns['handle_analysis_record'](update, context)
        ns['ai_json'].assert_not_called()

    async def test_duplicate_record_is_skipped(self):
        ns = fixture(processed={'-1002697986573:1007145': 1})
        update, context = update_for()
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['ai_json'].assert_not_called()
        ns['blacklist_user'].assert_not_called()
        self.assertIn('已处理过', update.effective_message.reply_text.call_args.args[0])

    async def test_malformed_record_is_rejected(self):
        ns = fixture()
        update, context = update_for('#分析\n随便一段没有 JSON 的文字')
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['ai_json'].assert_not_called()
        self.assertIn('无法解析', update.effective_message.reply_text.call_args.args[0])


class ActionTests(unittest.IsolatedAsyncioTestCase):
    async def test_authorized_sample_learns_and_bans(self):
        ns = fixture()
        update, context = update_for()
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['blacklist_user'].assert_awaited_once()
        args, kwargs = ns['blacklist_user'].await_args
        self.assertEqual(args[1], 9147964179)
        self.assertEqual(kwargs['chat_id'], 0)   # 记录群不能变成封禁目标
        self.assertIn('AI 判定', kwargs['auto_cause'])
        self.assertIn('fixture-model', kwargs['auto_cause'])
        self.assertIn('AI 判定违规', kwargs['reason'])
        sent = context.bot.send_message.await_args
        self.assertIn('#分析样本处置', sent.args[1])
        self.assertIn('-1002697986573:1007145', ns['ANALYSIS_PROCESSED'])

    async def test_local_library_hit_bans_with_word_rule_cause(self):
        ns = fixture(ai_data=None, name_hit='群发器')
        update, context = update_for()
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['blacklist_user'].assert_awaited_once()
        kwargs = ns['blacklist_user'].await_args.kwargs
        self.assertTrue(kwargs['auto_cause'].startswith('词库规则'))
        self.assertIn('命中词库', kwargs['reason'])

    async def test_ai_failure_without_local_hit_does_not_ban(self):
        ns = fixture(ai_data=None)
        update, context = update_for()
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['blacklist_user'].assert_not_called()
        card = context.bot.send_message.await_args.args[1]
        self.assertIn('AI 审核未完成', card)

    async def test_ai_only_contact_bot_bio_without_library_word_does_not_ban(self):
        ai = {
            'name_is_ad': False, 'name_evidence': '', 'name_keyword': '',
            'bio_is_ad': True,
            'bio_evidence': '请务必通过专属机器人留言 t.me/Ruin_robot',
            'bio_keyword': '',
            'text_is_ad': False, 'text_evidence': '', 'text_keyword': '',
            'reason': '简介中包含机器人联系方式',
        }
        ns = fixture(ai_data=ai)
        ns['auto_learn_profile_keyword'] = Mock(return_value=False)
        record = sample(bio='请务必通过专属机器人留言 t.me/Ruin_robot', bio_status='已读取')
        update, context = update_for(wire(record))
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['blacklist_user'].assert_not_called()
        card = context.bot.send_message.await_args.args[1]
        # 纯联系方式证据在字段校验阶段就被判「证据不符」，不会走到需人工确认。
        self.assertIn('证据不符', card)
        self.assertIn('本次不入库、不加黑', card)

    async def test_contact_only_bio_link_is_not_actionable(self):
        ai = {
            'name_is_ad': False, 'name_evidence': '', 'name_keyword': '',
            'bio_is_ad': True, 'bio_evidence': '请务必通过专属机器人留言 t.me/Ruin_robot',
            'bio_keyword': '', 'text_is_ad': False, 'text_evidence': '',
            'text_keyword': '', 'reason': '简介提供机器人联系方式',
        }
        ns = fixture(ai_data=ai)
        ns['auto_learn_profile_keyword'] = Mock(return_value=False)
        record = sample(bio='请务必通过专属机器人留言 t.me/Ruin_robot', bio_status='已读取')
        update, context = update_for(wire(record))
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['blacklist_user'].assert_not_called()
        card = context.bot.send_message.await_args.args[1]
        self.assertIn('证据不符', card)
        self.assertIn('未发现违规', card)

    async def test_card_reports_added_and_existing_libraries(self):
        ns = fixture()
        ns['config']['keywords'] = ['点击进入了解']
        update, context = update_for()
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        card = context.bot.send_message.await_args.args[1]
        self.assertIn('广告词库已在库「点击进入了解」', card)
        self.assertIn('违规昵称库新增「群发器」', card)

    async def test_card_explains_unconfirmed_cross_group_ban(self):
        from action_result import ActionResult
        rows = [dict(chat_id=-100 - i, title='群%d' % i, status='accepted') for i in range(5)]
        ns = fixture()
        ns['blacklist_user'] = AsyncMock(return_value=ActionResult('ban', rows))
        update, context = update_for()
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        card = context.bot.send_message.await_args.args[1]
        self.assertIn('均未回查确认', card)
        self.assertNotIn('未完成加黑', card)

    async def test_already_banned_user_is_not_rebanned(self):
        ns = fixture()
        ns['BANNED_USERS']['9147964179'] = {'reason': 'history'}
        update, context = update_for()
        with self.assertRaises(Stop):
            await ns['handle_analysis_record'](update, context)
        ns['blacklist_user'].assert_not_called()
        card = context.bot.send_message.await_args.args[1]
        self.assertIn('已在黑名单', card)


class LearningTests(unittest.TestCase):
    def record(self):
        return analysis_record.parse(wire())

    def merged(self):
        return analysis_record.merge_verdicts(
            self.record(), AI_VIOLATION, validate)

    def test_name_bio_and_ad_keywords_are_learned(self):
        ns = fixture()
        merged = self.merged()
        learned = ns['learn_analysis_findings'](self.record(), merged)
        self.assertEqual(learned['name'], '群发器')
        self.assertEqual(learned['text'], '点击进入了解')
        self.assertEqual(learned['states']['name'], 'added')
        self.assertEqual(learned['states']['text'], 'added')
        self.assertIn('点击进入了解', ns['config']['keywords'])
        ns['atomic_write'].assert_called()
        ns['learning_log'].record.assert_called()

    def test_existing_library_word_reports_exists_not_added(self):
        ns = fixture()
        ns['config']['keywords'] = ['点击进入了解']
        learned = ns['learn_analysis_findings'](self.record(), self.merged())
        self.assertEqual(learned['states']['text'], 'exists')
        self.assertEqual(learned['text'], '点击进入了解')
        ns['auto_learn_ad_keyword'].assert_not_called()
        self.assertEqual(ns['config']['keywords'], ['点击进入了解'])

    def test_local_hit_reports_existing_library_with_its_word(self):
        ns = fixture(ai_data=None, text_hit='命中广告秒封词库「日赚30000」')
        merged = analysis_record.merge_verdicts(
            self.record(), None, validate, {'text': '命中广告秒封词库「日赚30000」'})
        learned = ns['learn_analysis_findings'](self.record(), merged)
        self.assertEqual(learned['states']['text'], 'exists')
        self.assertEqual(learned['local_words']['text'], '日赚30000')

    def test_duplicate_ad_keyword_is_not_written_twice(self):
        ns = fixture()
        ns['config']['keywords'] = ['进了解']
        self.assertEqual(ns['learn_analysis_ad_keyword']('进了解'), '')
        ns['auto_learn_ad_keyword'].assert_not_called()
        self.assertEqual(ns['config']['keywords'], ['进了解'])

    def test_unusable_short_keyword_is_rejected(self):
        ns = fixture()
        self.assertEqual(ns['learn_analysis_ad_keyword']('AB'), '')
        ns['auto_learn_ad_keyword'].assert_not_called()


class ReceiptDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_non_participant_readback_is_not_unknown(self):
        import action_result as ar
        from telegram.error import BadRequest

        class Bot:
            async def get_chat_member(self, chat_id, uid):
                raise BadRequest('Bad Request: user not found')

        result = ar.ActionResult('ban', [dict(chat_id=-1001, title='甲群', status='accepted')])
        refreshed = await ar.refresh_action_result(Bot(), result, 1)
        self.assertEqual(refreshed.rows[0]['current_state'], 'not_member')

    def test_receipt_shows_not_in_group(self):
        import notification_format as fmt
        from action_result import ActionResult
        rows = [dict(chat_id=-1001, title='甲群', status='accepted', current_state='not_member')]
        text = '\n'.join(fmt.action_result(ActionResult('ban', rows)))
        self.assertIn('甲群：不在群', text)
        self.assertNotIn('未确认', text)


if __name__ == '__main__':
    unittest.main()
