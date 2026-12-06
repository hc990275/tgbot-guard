"""Self-service in the requester's own DM. No caller-supplied user or group IDs."""
import asyncio
from dataclasses import dataclass
import secrets
import time

from telegram.error import BadRequest


PROMPT = '自助解封验证（所有受控群）'
START_TEXT = frozenset(('自助解封', '自助解封（所有群）', '解封', '申诉'))


@dataclass
class Ticket:
    question: str
    answer: str
    until: float
    message_id: int = 0
    tries: int = 3
    consumed: bool = False


class Challenges:
    """In-memory, one-use tickets bound to (bot, DM user, bot question message).

    The arithmetic question confirms intent; Telegram supplies account identity.
    No await between validation and consumption, including under concurrent_updates.
    """
    def __init__(self, clock=time.monotonic, capacity=4096):
        self.clock, self.capacity = clock, capacity
        self.items = {}

    def start(self, key):
        now = self.clock()
        old = self.items.get(key)
        if old and now < old.until:
            return ('cooldown' if old.consumed else 'active'), None
        if len(self.items) >= self.capacity:
            self.items = {k: t for k, t in self.items.items() if now < t.until}
            if len(self.items) >= self.capacity:
                return 'busy', None
        a, b = 11 + secrets.randbelow(79), 10 + secrets.randbelow(80)
        ticket = Ticket(f'{a} + {b}', str(a + b), now + 120)
        self.items[key] = ticket
        return 'new', ticket

    def check(self, key, mid, answer):
        ticket = self.items.get(key)
        now = self.clock()
        if (not ticket or ticket.consumed or now >= ticket.until or mid <= 0
                or mid != ticket.message_id):
            return 'expired'
        if answer != ticket.answer:
            ticket.tries -= 1
            if ticket.tries:
                return 'wrong'
            ticket.consumed, ticket.until = True, now + 60
            return 'locked'
        ticket.consumed, ticket.until = True, now + 60
        return 'verified'


def personal_dm(update):
    user, chat, msg = update.effective_user, update.effective_chat, update.effective_message
    return bool(user and not user.is_bot and chat and chat.type == 'private' and chat.id == user.id
                and user.id > 0 and msg and not getattr(msg, 'business_connection_id', None)
                and not getattr(msg, 'sender_chat', None) and not getattr(msg, 'forward_origin', None)
                and not getattr(update, 'edited_message', None))


def targets(states):
    """Only enabled groups from local management configuration, never from an update."""
    return {int(key): str(state.get('title') or key) for key, state in states.items()
            if isinstance(state, dict) and state.get('enabled') is True
            and str(key).startswith('-') and str(key)[1:].isascii() and str(key)[1:].isdigit()
            and int(key) < 0}


def _can_moderate(member, uid):
    return (member.user.id == uid and (member.status == 'creator' or
            (member.status == 'administrator' and getattr(member, 'can_restrict_members', False) is True)))


async def _status(bot, cid, uid):
    try:
        member = await bot.get_chat_member(cid, uid)
    except BadRequest as exc:
        # Only a member lookup in an already verified group can establish absence.
        if str(exc).casefold().replace(' ', '_') in ('user_not_participant', 'participant_id_invalid'):
            return 'absent', None
        raise
    if member.user.id != uid:
        raise ValueError('identity mismatch')
    return member.status, member


async def restore_group(bot, cid, uid, owner_id, enabled):
    """Apply the operator's standing recovery policy only where they can administer it."""
    if not enabled(cid) or cid >= 0 or not owner_id:
        return 'unauthorized'
    chat = await bot.get_chat(cid)
    if chat.id != cid or chat.type not in ('group', 'supergroup'):
        return 'unauthorized'
    if not _can_moderate(await bot.get_chat_member(cid, owner_id), owner_id):
        return 'unauthorized'
    if not _can_moderate(await bot.get_chat_member(cid, bot.id), bot.id):
        return 'unauthorized'
    status, member = await _status(bot, cid, uid)
    clear = ('member', 'creator', 'administrator', 'left', 'absent')
    if status in clear:
        return 'unchanged'
    if not enabled(cid):
        return 'unauthorized'
    if status == 'kicked':
        if await bot.unban_chat_member(cid, uid, only_if_banned=True) is not True:
            return 'unconfirmed'
        status, member = await _status(bot, cid, uid)
        return 'restored' if status in clear else 'unconfirmed'
    if status != 'restricted':
        return 'unconfirmed'
    perms = chat.permissions
    fields = {} if perms is None else {k: v for k, v in perms.to_dict().items()
                                       if k.startswith('can_') and isinstance(v, bool)}
    if not fields:
        return 'unconfirmed'
    def matches(m):
        return all(getattr(m, k, None) is v for k, v in fields.items())
    if matches(member):
        return 'unchanged'
    if await bot.restrict_chat_member(cid, uid, permissions=perms, use_independent_chat_permissions=True) is not True:
        return 'unconfirmed'
    status, member = await _status(bot, cid, uid)
    return 'restored' if status in clear or (status == 'restricted' and matches(member)) else 'unconfirmed'


async def sweep(bot, uid, owner_id, group_control, chat_lock):
    groups = targets(group_control.states)
    rows = []
    for cid, title in groups.items():
        try:
            async with chat_lock(cid, uid):
                state = await asyncio.wait_for(restore_group(bot, cid, uid, owner_id, group_control.enabled), 20)
        except Exception as exc:
            rows.append(dict(chat_id=cid, title=title, status='unknown', stage='self_service', error_type=type(exc).__name__))
            continue
        row = dict(chat_id=cid, title=title, stage='self_service', outcome=state)
        if state == 'restored':
            row['status'] = 'confirmed'
        elif state == 'unchanged':
            row.update(status='skipped', skip_reason='当前无需解除限制')
        else:
            row.update(status='unknown', error_type=state)
        rows.append(row)
    return groups, rows
