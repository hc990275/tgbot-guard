"""封禁/解封/加白加黑的一致性：清两库、存证、白名单不进杀神库。"""
import ast
import asyncio
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))
SRC = Path(__file__).with_name('app.py').read_text('utf-8')


def fn(name):
    return next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == name)


class BanConsistencyTests(unittest.TestCase):
    def test_purge_ban_records_clears_both(self):
        node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'purge_ban_records')
        ns = {
            'BANNED_USERS': {'123': {}},
            'remove_banned_user': lambda uid: ns['BANNED_USERS'].pop(str(uid), None),
            'remove_god_banned_user': lambda uid, *, strict=False: True,
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<p>', 'exec'), ns)
        own, god = ns['purge_ban_records'](123)
        self.assertTrue(own)
        self.assertTrue(god)
        self.assertNotIn('123', ns['BANNED_USERS'])

    def test_whitelist_and_blacklist_send_audit(self):
        for name in ('whitelist_user', 'blacklist_user'):
            src = ast.unparse(fn(name))
            self.assertIn('record_audit', src, name)
        # 加白通过统一解封事务提交 trusted/两库/免审；加黑移出 trusted+免审
        wl = ast.unparse(fn('whitelist_user'))
        self.assertIn('unban_user_everywhere', wl)
        self.assertIn('add_to_trusted=True', wl)
        bl = ast.unparse(fn('blacklist_user'))
        self.assertIn('trusted.remove', bl)
        self.assertIn('ban_user_everywhere', bl)

    def test_unban_everywhere_clears_both_and_all_groups(self):
        src = ast.unparse(fn('unban_user_everywhere'))
        self.assertIn('purge_ban_records', src)
        self.assertIn('unban_and_restore_user', src)
        self.assertIn('record_audit', src)

    def test_god_sync_skips_whitelist(self):
        src = ast.unparse(fn('sync_god_banned_from_worker'))
        self.assertIn('trusted', src)
        self.assertIn('fast_track.is_member', src)

    def test_all_unban_entries_use_unified_helper(self):
        # 管理员解封卡片、快捷解封、自助解封都走统一函数
        for name in ('mgr_risk_callback', 'quick_unban_callback', 'sticker_return_gate'):
            src = ast.unparse(fn(name))
            self.assertIn('unban_user_everywhere', src, name)

    def test_all_ban_entries_record_audit(self):
        # emoji 命中、check 判广告、加黑、一键封禁都产生存证
        self.assertIn('record_audit', ast.unparse(fn('cmd_check_user')))
        self.assertIn('blacklist_user', ast.unparse(fn('cmd_emoji_ids')))
        self.assertIn('blacklist_user', ast.unparse(fn('mgr_risk_callback')))
        self.assertIn('send_audit_log', ast.unparse(fn('_finalize_ban')))

    def test_timeout_ban_label_is_short_and_only_emitted_after_ban(self):
        node = fn('_finalize_ban')
        call = next(n for n in ast.walk(node) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Name) and n.func.id == 'send_audit_log')
        label = next(k.value for k in call.keywords if k.arg == 'action_type')
        self.assertEqual(eval(compile(ast.Expression(label), '<label>', 'eval'),
                              {'sticker_timeout': False}), '禁言超时 · 永久封禁')
        self.assertEqual(eval(compile(ast.Expression(label), '<label>', 'eval'),
                              {'sticker_timeout': True}), '自助解封超时 · 永久封禁')
        src = ast.unparse(node)
        self.assertLess(src.index('await ensure_permanent_ban'), src.index('send_audit_log'))
        self.assertNotIn('禁言超时未解封 · 永久封禁', src)


class TimeoutBanFanOutTests(unittest.TestCase):
    def test_mute_timeout_ban_covers_every_controlled_group(self):
        # 线上 #1829：禁言超时只封了本群，回执显示「封禁目标群组：1 个」。
        # 用户已进全局黑名单，其余受控群必须一起封，账目也要列全。
        src = ast.unparse(fn('_finalize_ban'))
        self.assertIn('ban_user_everywhere', src)
        self.assertIn('skip_chat_ids={chat_id}', src)
        self.assertIn('persist_record=False', src)
        self.assertIn('CROSS_BAN_TOTAL_TIMEOUT', src)
        self.assertIn('await asyncio.wait_for', src)
        # 超时或异常仍要有回执，不能丢卡或丢账。
        self.assertIn('ban_receipt', src)

    def test_fan_out_happens_after_the_source_group_ban(self):
        src = ast.unparse(fn('_finalize_ban'))
        self.assertLess(src.index('await ensure_permanent_ban'), src.index('ban_user_everywhere'))
        self.assertLess(src.index('ban_user_everywhere'), src.index('send_audit_log'))

    def test_mute_timeout_fan_out_emits_cross_group_stage_log(self):
        # #1829 复盘：禁言超时路径没有 stage=cross_group 日志，后台看不出是否真的
        # 逐群执行、耗时多少、成功几群。补一条带 trigger 的阶段日志，超时/回落也留痕。
        src = ast.unparse(fn('_finalize_ban'))
        self.assertIn('stage=cross_group', src)
        self.assertIn('trigger=mute_timeout', src)
        self.assertIn('elapsed=', src)
        self.assertIn('succeeded=', src)
        self.assertIn('total=', src)
        self.assertIn("'timeout'", src)

    def test_status_exposes_unconfirmed_ban_counter(self):
        # 后台要能直接看到「封禁状态回查未确认」累计次数，而不是翻日志。
        src = ast.unparse(fn('handle_status'))
        self.assertIn('ban_unconfirmed', src)
        self.assertIn('ban_unconfirmed_stats', src)


class RemoveBannedUnconditionalTests(unittest.TestCase):
    def _run_remove(self, record):
        node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'remove_banned_user')
        ns = {
            'BANNED_USERS': {'9162783095': record},
            'BANNED_USERS_FILE': Path('/fake/banned.json'),
            'atomic_write': Mock(),
            'json': __import__('json'),
            'logger': NS(info=Mock()),
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<r>', 'exec'), ns)
        ns['remove_banned_user'](9162783095)
        return ns

    def test_removes_timeout_unban_record(self):
        ns = self._run_remove({
            'reason': '超时未解封: 命中杀神黑名单库: 杀神实时查验: SpamGP',
            'banned_at': '2026-11-18 15:35:08',
        })
        self.assertNotIn('9162783095', ns['BANNED_USERS'])
        ns['atomic_write'].assert_called_once()

    def test_source_no_longer_gates_on_confirmed(self):
        node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'remove_banned_user')
        body = [n for n in node.body if not (isinstance(n, ast.Expr)
                and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str))]
        code = ast.unparse(ast.Module(body=body, type_ignores=[]))
        self.assertNotIn('confirmed_ban_record', code)


class UnbanToWhitelistTests(unittest.TestCase):
    def test_unban_adds_to_trusted_by_default(self):
        src = ast.unparse(fn('unban_user_everywhere'))
        self.assertIn('add_to_trusted: bool=True', src)
        self.assertIn('trusted.append', src)
        self.assertIn('trusted.json', src)

    def test_whitelist_user_uses_confirmation_gated_unban_transaction(self):
        src = ast.unparse(fn('whitelist_user'))
        self.assertIn('add_to_trusted=True', src)
        self.assertIn('state_committed', src)

    def test_unban_state_commit_is_after_all_group_results(self):
        src = ast.unparse(fn('unban_user_everywhere'))
        self.assertLess(src.index('confirmed ='), src.index('purge_ban_records(uid)'))
        self.assertIn("'held'", src)

    def test_blacklist_removes_from_trusted(self):
        src = ast.unparse(fn('blacklist_user'))
        self.assertIn('trusted.remove', src)


class HandlerStop(Exception):
    pass


class PermissionFixture:
    """离线权限夹具；线上另用真实 PTB ChatPermissions 验证构造和序列化。"""
    def __init__(self, **fields):
        self.__dict__.update(fields)


def moderation_namespace():
    clock = NS(now=1000.0)
    tasks = []
    user = NS(id=42, username='fixture_user', full_name='Fixture User', is_bot=False)
    chat = NS(id=-1001, title='Fixture Group', type='supergroup', username='fixture_group')
    record = {'deadline': 1120.0, 'started_at': 1000.0, 'reason': '杀神测试来源',
              'user_id': user.id, 'username': user.username, 'full_name': user.full_name}
    restricted = NS(user=user, status='restricted', can_send_messages=False, is_member=True)
    member = NS(user=user, status='member')
    bot = NS(id=9, get_chat_member=AsyncMock(return_value=restricted),
             restrict_chat_member=AsyncMock(return_value=True))
    def spawn(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task
    ns = {'asyncio': asyncio, 'datetime': datetime, 'timezone': timezone,
          'time': NS(time=lambda: clock.now, monotonic=lambda: clock.now),
          'config': {'admin_tg_id': 99, 'trusted': []}, 'RECENTLY_UNBANNED': {},
          'MUTE_REPAIR_LIMIT': 3, 'MUTE_REPAIR_MIN_REMAINING': 35,
          'pending': {'-1001:42': record}, 'USER_INFO_CACHE': {},
          'ChatPermissions': PermissionFixture, 'Update': object,
          'ContextTypes': NS(DEFAULT_TYPE=object), 'ApplicationHandlerStop': HandlerStop,
          'moderation_lock': lambda *args: asyncio.Lock(),
          'group_control': NS(active=AsyncMock(return_value=True)),
          'is_manager': AsyncMock(return_value=False), 'logger': Mock(),
          'record_audit': AsyncMock(), 'save_state': Mock(), 'schedule_ban': Mock(),
          'spawn': spawn, 'sticker_return_gate': AsyncMock(),
          'inspect_new_member': AsyncMock(), '_display_identity': lambda uid, username, name: (name, '@'+username)}
    names = ('mute_permissions', 'review_release_exempt', 'delete_review_message',
             'member_can_send_messages', 'observe_pending_permission_change',
             'pending_review_message_gate', 'on_chat_member_update', '_punish')
    nodes = [next(n for n in TREE.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                  and n.name == name) for name in names]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), '<moderation>', 'exec'), ns)
    return ns, clock, tasks, user, chat, record, bot, restricted, member


class PendingMessageSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_pending_repeat_deletes_without_reset_or_notifications(self):
        ns, clock, tasks, user, chat, record, bot, *_ = moderation_namespace()
        msg = NS(message_id=501, delete=AsyncMock(return_value=True))
        await ns['_punish'](msg, user, chat, '命中杀神黑名单库', NS(bot=bot))
        msg.delete.assert_awaited_once()
        bot.restrict_chat_member.assert_not_awaited()
        self.assertIs(ns['pending']['-1001:42'], record)
        self.assertEqual(record['deadline'], 1120.0)
        ns['schedule_ban'].assert_not_called()
        self.assertEqual(tasks, [])

    async def test_pending_null_message_does_not_raise(self):
        ns, _, tasks, user, chat, record, bot, *_ = moderation_namespace()
        await ns['_punish'](None, user, chat, '杀神', NS(bot=bot))
        bot.restrict_chat_member.assert_not_awaited()
        self.assertEqual(tasks, [])

    async def test_delete_failure_is_logged_not_claimed_success(self):
        ns, *_ = moderation_namespace()
        msg = NS(message_id=501, delete=AsyncMock(side_effect=RuntimeError('offline failure')))
        self.assertFalse(await ns['delete_review_message'](msg, -1001, 42))
        ns['logger'].warning.assert_called_once()
        ns['logger'].info.assert_not_called()

    async def test_gate_blocks_even_commands_before_normal_handlers(self):
        ns, _, tasks, user, chat, record, bot, *_ = moderation_namespace()
        msg = NS(message_id=501, text='/check', sender_chat=None,
                 delete=AsyncMock(return_value=True))
        update = NS(effective_message=msg, effective_user=user, effective_chat=chat)
        with self.assertRaises(HandlerStop):
            await ns['pending_review_message_gate'](update, NS(bot=bot))
        msg.delete.assert_awaited_once()
        self.assertEqual(record['deadline'], 1120.0)
        self.assertEqual(tasks, [])

    async def test_gate_preserves_sticker_verification(self):
        ns, _, _, user, chat, record, bot, *_ = moderation_namespace()
        record['stage'] = 'return_sticker'
        msg = NS(message_id=501, sticker=object(), delete=AsyncMock(return_value=True))
        update = NS(effective_message=msg, effective_user=user, effective_chat=chat)
        await ns['pending_review_message_gate'](update, NS(bot=bot))
        ns['sticker_return_gate'].assert_awaited_once_with(update, NS(bot=bot))
        msg.delete.assert_not_awaited()

    async def test_gate_does_not_block_trusted_admin_or_paused(self):
        for kind in ('trusted', 'recent_release', 'administrator', 'paused'):
            with self.subTest(kind=kind):
                ns, _, _, user, chat, record, bot, *_ = moderation_namespace()
                if kind == 'trusted': ns['config']['trusted'] = [user.id]
                if kind == 'recent_release': ns['RECENTLY_UNBANNED'][user.id] = 2000
                if kind == 'administrator': ns['is_manager'].return_value = True
                if kind == 'paused': record['paused'] = True
                msg = NS(message_id=501, delete=AsyncMock(return_value=True))
                update = NS(effective_message=msg, effective_user=user, effective_chat=chat)
                await ns['pending_review_message_gate'](update, NS(bot=bot))
                msg.delete.assert_not_awaited()


class PermissionOverrideSafetyTests(unittest.IsolatedAsyncioTestCase):
    def event(self, user, chat, old_member, new_member, actor_id=7):
        return NS(chat=chat, old_chat_member=old_member, new_chat_member=new_member,
                  from_user=NS(id=actor_id, username='fixture_bot', full_name='Fixture Bot', is_bot=True),
                  date=datetime.fromtimestamp(1001, timezone.utc))

    async def test_external_unmute_restricts_using_same_deadline_and_audits_actor(self):
        ns, _, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
        bot.get_chat_member.side_effect = [member, restricted]
        cm = self.event(user, chat, restricted, member)
        await ns['on_chat_member_update'](NS(chat_member=cm, update_id=100), NS(bot=bot))
        await asyncio.gather(*tasks)
        call = bot.restrict_chat_member.call_args
        self.assertEqual(call.args[:2], (chat.id, user.id))
        self.assertFalse(call.args[2].can_send_messages)
        self.assertFalse(call.args[2].can_send_other_messages)
        self.assertTrue(call.kwargs['use_independent_chat_permissions'])
        self.assertEqual(call.kwargs['until_date'].timestamp(), 1120.0)
        self.assertEqual(record['deadline'], 1120.0)
        ns['schedule_ban'].assert_not_called()
        self.assertIn('Fixture Bot', ns['record_audit'].call_args.args[3])
        self.assertIn('7', ns['record_audit'].call_args.args[3])
        self.assertIn('回查确认', ns['record_audit'].call_args.args[4])

    async def test_restricted_false_to_restricted_true_also_detected(self):
        ns, _, tasks, user, chat, record, bot, restricted, _ = moderation_namespace()
        allowed = NS(user=user, status='restricted', can_send_messages=True, is_member=True)
        bot.get_chat_member.side_effect = [allowed, restricted]
        await ns['observe_pending_permission_change'](self.event(user, chat, restricted, allowed), bot, 1)
        await asyncio.gather(*tasks)
        bot.restrict_chat_member.assert_awaited_once()

    async def test_self_updates_and_legal_release_are_not_restricted(self):
        for kind in ('self', 'trusted', 'recent_release', 'sticker', 'paused', 'expired'):
            with self.subTest(kind=kind):
                ns, clock, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
                if kind == 'trusted': ns['config']['trusted'] = [user.id]
                if kind == 'recent_release': ns['RECENTLY_UNBANNED'][user.id] = 2000
                if kind == 'sticker': record['stage'] = 'return_sticker'
                if kind == 'paused': record['paused'] = True
                if kind == 'expired': clock.now = 1121
                actor = bot.id if kind == 'self' else 7
                await ns['observe_pending_permission_change'](self.event(user, chat, restricted, member, actor), bot, 1)
                await asyncio.gather(*tasks)
                bot.restrict_chat_member.assert_not_awaited()

    async def test_latest_state_blocks_stale_event_replay(self):
        ns, _, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
        bot.get_chat_member.return_value = restricted
        await ns['observe_pending_permission_change'](self.event(user, chat, restricted, member), bot, 1)
        await asyncio.gather(*tasks)
        bot.restrict_chat_member.assert_not_awaited()
        self.assertIn('无需重复', ns['record_audit'].call_args.args[4])

    async def test_promoted_admin_is_not_restricted(self):
        ns, _, tasks, user, chat, record, bot, restricted, _ = moderation_namespace()
        admin = NS(user=user, status='administrator')
        bot.get_chat_member.return_value = admin
        await ns['observe_pending_permission_change'](self.event(user, chat, restricted, admin), bot, 1)
        await asyncio.gather(*tasks)
        bot.restrict_chat_member.assert_not_awaited()

    async def test_short_remaining_time_does_not_create_permanent_mute(self):
        ns, clock, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
        clock.now = 1100  # 剩20秒；Telegram 此时的限制可能被解释为永久。
        bot.get_chat_member.return_value = member
        await ns['observe_pending_permission_change'](self.event(user, chat, restricted, member), bot, 1)
        await asyncio.gather(*tasks)
        bot.restrict_chat_member.assert_not_awaited()
        self.assertEqual(record['deadline'], 1120)
        self.assertIn('不足35秒', ns['record_audit'].call_args.args[4])

    async def test_three_repairs_then_one_conflict_alert(self):
        ns, _, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
        for event_id in range(1, 6):
            bot.get_chat_member.side_effect = [member, restricted] if event_id <= 3 else [member]
            await ns['observe_pending_permission_change'](self.event(user, chat, restricted, member), bot, event_id)
        await asyncio.gather(*tasks)
        self.assertEqual(bot.restrict_chat_member.await_count, 3)
        self.assertEqual(record['deadline'], 1120)
        self.assertEqual(ns['record_audit'].await_count, 4)
        self.assertTrue(record['mute_repair_limit_reported'])

    async def test_duplicate_update_not_repaired_twice(self):
        ns, _, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
        bot.get_chat_member.side_effect = [member, restricted]
        cm = self.event(user, chat, restricted, member)
        await ns['observe_pending_permission_change'](cm, bot, 100)
        await ns['observe_pending_permission_change'](cm, bot, 100)
        await asyncio.gather(*tasks)
        bot.restrict_chat_member.assert_awaited_once()

    async def test_unban_during_lookup_does_not_restore_old_mute(self):
        ns, _, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
        async def release(*args):
            ns['pending'].clear()
            ns['config']['trusted'].append(user.id)
            return member
        bot.get_chat_member.side_effect = release
        await ns['observe_pending_permission_change'](self.event(user, chat, restricted, member), bot, 1)
        await asyncio.gather(*tasks)
        bot.restrict_chat_member.assert_not_awaited()
        self.assertEqual(ns['pending'], {})

    async def test_api_failure_is_audited_as_not_verified(self):
        ns, _, tasks, user, chat, record, bot, restricted, member = moderation_namespace()
        bot.get_chat_member.return_value = member
        bot.restrict_chat_member.return_value = False
        await ns['observe_pending_permission_change'](self.event(user, chat, restricted, member), bot, 1)
        await asyncio.gather(*tasks)
        self.assertIn('失败', ns['record_audit'].call_args.args[4])
        self.assertNotIn('回查确认不可发言', ns['record_audit'].call_args.args[4])
        self.assertEqual(record['deadline'], 1120)

    def test_unknown_permissions_are_not_treated_as_restored(self):
        ns, *_ = moderation_namespace()
        self.assertIsNone(ns['member_can_send_messages'](NS(status='restricted')))
        self.assertFalse(ns['member_can_send_messages'](NS(status='restricted', is_member=False, can_send_messages=True)))


class BlacklistGuardWiringTests(unittest.TestCase):
    def test_timeout_records_are_not_filtered_out_of_guards(self):
        for name in ('_inspect_new_member', 'tg_message_handler'):
            node = fn(name)
            for if_node in (n for n in ast.walk(node) if isinstance(n, ast.If)):
                test = ast.unparse(if_node.test)
                if 'BANNED_USERS' in test:
                    self.assertNotIn('confirmed_ban_record', test)

    def test_pending_gate_covers_commands_before_command_handlers(self):
        node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'register_handlers')
        gate = next(n for n in ast.walk(node) if isinstance(n, ast.Call)
                    and isinstance(n.func, ast.Attribute) and n.func.attr == 'add_handler'
                    and 'pending_review_message_gate' in ast.unparse(n))
        self.assertEqual(next(ast.literal_eval(k.value) for k in gate.keywords if k.arg == 'group'), -1)


class BlacklistEntrySafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_blacklist_entry_is_enforced_on_join(self):
        tasks = []
        def spawn(coro):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task
        ns = {'USER_INFO_CACHE': {}, 'CHAT_USERNAMES': {},
              'BANNED_USERS': {'42': {'reason': '超时未解封: 杀神测试来源', 'chat_title': 'Fixture Group'}},
              'logger': Mock(), 'ensure_permanent_ban': AsyncMock(),
              'record_stat': Mock(), 'spawn': spawn, 'send_audit_log': AsyncMock()}
        exec(compile(ast.Module(body=[fn('_inspect_new_member')], type_ignores=[]), '<join>', 'exec'), ns)
        user = NS(id=42, is_bot=False, username='fixture_user', full_name='Fixture User')
        chat = NS(id=-1001, username='fixture_group', title='Fixture Group')
        result = await ns['_inspect_new_member'](user, chat, object())
        await asyncio.gather(*tasks)
        self.assertTrue(result[0])
        ns['ensure_permanent_ban'].assert_awaited_once()
        ns['send_audit_log'].assert_awaited_once()


if __name__ == '__main__':
    unittest.main()
