import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import private_appeal as appeal
import tg_command_menu as menu


class PrivateAppealTests(unittest.IsolatedAsyncioTestCase):
    def test_reply_is_bound_to_user_message_and_deadline(self):
        now = [10]
        store = appeal.Challenges(clock=lambda: now[0])
        key = (1, 42)
        _, ticket = store.start(key)
        ticket.message_id = 18
        self.assertEqual(store.check((1, 43), 18, ticket.answer), 'expired')
        self.assertEqual(store.check(key, 99, ticket.answer), 'expired')
        self.assertEqual(store.check(key, 18, ticket.answer), 'verified')
        self.assertEqual(store.check(key, 18, ticket.answer), 'expired')
        now[0] += 121
        _, second = store.start(key)
        second.message_id = 19
        now[0] += 120
        self.assertEqual(store.check(key, 19, second.answer), 'expired')

    async def test_cross_group_result_distinguishes_unban_and_missing_rights(self):
        uid, owner = 42, 9
        banned = {-1, -2}
        async def member(cid, who):
            status = ('creator' if who == owner else ('administrator' if cid == -1 else 'member')
                      if who == 1 else 'kicked' if cid in banned else 'left')
            return NS(user=NS(id=who), status=status, can_restrict_members=status=='administrator')
        async def unban(cid, who, *, only_if_banned):
            self.assertEqual(who, uid)
            self.assertTrue(only_if_banned)
            banned.remove(cid)
            return True
        bot = NS(id=1, get_chat=AsyncMock(side_effect=lambda cid:NS(id=cid,type='supergroup')),
                 get_chat_member=member, unban_chat_member=AsyncMock(side_effect=unban))
        states = {'-1': {'enabled': True}, '-2': {'enabled': True}, '-3': {'enabled': False}}
        groups, rows = await appeal.sweep(bot, uid, owner, NS(states=states, enabled=lambda cid:states[str(cid)]['enabled']),lambda *_:asyncio.Lock())
        self.assertEqual(set(groups), {-1,-2})
        self.assertEqual([r['status'] for r in rows], ['confirmed','unknown'])
        self.assertEqual(banned, {-2})

    async def test_slash_and_menu_publish_public_private_commands(self):
        bot = NS(set_my_commands=AsyncMock(return_value=True),set_chat_menu_button=AsyncMock(return_value=True))
        self.assertTrue(await menu.publish(bot, 9))
        private = next(c.args[0] for c in bot.set_my_commands.await_args_list if c.kwargs['scope'].type=='all_private_chats')
        self.assertEqual({c.command for c in private},{'selfunban','start','help','api'})
        self.assertEqual(bot.set_chat_menu_button.await_args.kwargs['menu_button'].type,'commands')
