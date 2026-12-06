"""Complete per-chat action receipts; the integer value stays backward compatible."""
import asyncio
from contextlib import asynccontextmanager
from functools import wraps
import logging
import time


logger = logging.getLogger(__name__)
_user_actions = {}
# 「封禁状态回查未确认」累计计数：进程内统计，重启清零，只供后台观测，
# 不参与处置决策，也不影响每张回执的如实状态。
_ban_unconfirmed = {'total': 0, 'last_at': 0.0, 'last_chat_id': 0, 'last_error': ''}


def note_unconfirmed_ban(chat_id, error_type):
    _ban_unconfirmed['total'] += 1
    _ban_unconfirmed['last_at'] = time.time()
    _ban_unconfirmed['last_chat_id'] = int(chat_id)
    _ban_unconfirmed['last_error'] = str(error_type or '')


def ban_unconfirmed_stats():
    return dict(_ban_unconfirmed)


@asynccontextmanager
async def user_action_lock(uid):
    """Serialize conflicting actions across chats, reentrant only for the same task."""
    entry = _user_actions.setdefault(int(uid), dict(lock=asyncio.Lock(), owner=None, depth=0, users=0))
    task = asyncio.current_task()
    entry['users'] += 1
    acquired = False
    try:
        if entry['owner'] is not task:
            await entry['lock'].acquire()
            entry['owner'] = task
        entry['depth'] += 1
        acquired = True
        yield
    finally:
        if acquired:
            entry['depth'] -= 1
            if entry['depth'] == 0:
                entry['owner'] = None
                entry['lock'].release()
        entry['users'] -= 1
        if entry['users'] == 0:
            _user_actions.pop(int(uid), None)


def serialize_user_action(function, uid_position):
    @wraps(function)
    async def wrapped(*args, **kwargs):
        uid = kwargs['uid'] if 'uid' in kwargs else args[uid_position]
        async with user_action_lock(uid):
            return await function(*args, **kwargs)
    return wrapped


def exclusion_reason(row):
    """An exclusion must be explicit; API failures/unknown states are not skips."""
    value = row.get('skip_reason')
    return ' '.join(value.split())[:120] if isinstance(value, str) else ''


class ActionResult(int):
    def __new__(cls, action, rows=(), *, notes=()):
        rows = [dict(row) for row in rows]
        obj = super().__new__(cls, sum(row['status'] == 'confirmed' for row in rows))
        obj.action, obj.rows, obj.notes = action, rows, list(notes)
        return obj

    def as_dict(self):
        counts = {key: sum(row['status'] == key for row in self.rows)
                  for key in ('confirmed', 'accepted', 'failed', 'unknown', 'skipped')}
        data = dict(action=self.action, total=len(self.rows), **counts,
                    groups=[dict(row) for row in self.rows], notes=list(self.notes))
        if type(getattr(self, 'state_committed', None)) is bool:
            data['state_committed'] = self.state_committed
        return data

    def summary(self):
        data = self.as_dict()
        label = '封禁' if self.action == 'ban' else '解封'
        skipped = sum(row['status'] == 'skipped' and bool(exclusion_reason(row)) for row in self.rows)
        unknown = data['unknown'] + data['skipped'] - skipped
        lines = [f"{label}目标 {data['total']} 群：回查确认 {data['confirmed']}，"
                 f"仅API接受 {data['accepted']}，失败 {data['failed']}，"
                 f"未确认 {unknown}" + (f"，跳过 {skipped}" if skipped else '')]
        labels = {'confirmed': '回查确认', 'accepted': 'API已接受，状态未确认',
                  'failed': '失败', 'unknown': '未确认', 'skipped': '跳过'}
        for row in self.rows:
            title = str(row.get('title') or '群名未获取').replace('\n', ' ')[:100]
            detail = ' / '.join(str(row[key]) for key in ('stage', 'error_type') if row.get(key))
            status = labels[row['status']]
            if row['status'] == 'skipped':
                excluded = exclusion_reason(row)
                status = f'跳过（{excluded}）' if excluded else '未确认（未记录排除原因）'
            lines.append(f"• {title} ({row['chat_id']})：{status}"
                         + (f'（{detail}）' if detail else ''))
            if self.action == 'ban' and 'revoke_messages' in row:
                revoke = {'accepted': '全消息撤回请求已随封禁API接受',
                          'failed': '全消息撤回请求失败', 'unknown': '全消息撤回请求未确认'}
                cleanup = row.get('cleanup', {})
                text = revoke.get(row['revoke_messages'], '全消息撤回请求未确认')
                if 'known' in cleanup:
                    text += (f"；已知 {cleanup['known']} 条补删：API接受 {cleanup['accepted']}，"
                             f"失败 {cleanup['failed']}，未确认 {cleanup['unknown']}")
                else:
                    text += '；已知消息补删未完成'
                if cleanup.get('error_type'):
                    text += f"（{cleanup['error_type']}）"
                lines.append('  🧹 ' + text)
        lines.extend(self.notes)
        if not self.rows:
            lines.append('没有可执行的目标群，未宣称全网完成')
        return '\n'.join(lines)


def action_summary(result):
    if isinstance(result, ActionResult):
        return result.summary()
    return f'旧接口确认 {int(result)} 群；目标及逐群结果未记录，不能据此宣称全网完成'


def action_payload(result):
    if isinstance(result, ActionResult):
        return result.as_dict()
    return dict(confirmed=int(result), total=None, groups=[], incomplete_receipt=True)


def target_chats(states, chat_id=0, chat_title='', titles=None):
    """Only groups are moderation targets; never ban a private admin/sink chat."""
    targets = {}
    for raw, state in states.items():
        try:
            cid = int(raw)
        except (ValueError, TypeError):
            continue
        if cid < 0:
            targets[cid] = ((state or {}).get('title') or (titles or {}).get(cid) or '')
    if chat_id and int(chat_id) < 0:
        targets[int(chat_id)] = chat_title or targets.get(int(chat_id), '')
    return sorted(targets.items())


async def ban_receipt(bot, chat_id, uid, title='', *, called=True, attempts=2, retry_delay=0.5):
    """Read back the ban state; Telegram may lag right after a successful call.

    ``attempts`` > 1 re-reads a transient "not yet kicked" state instead of
    reporting 未确认 for a ban that the API already accepted. A permanent ban
    is the only confirmation; a missing ``until_date`` field is not.
    """
    row = dict(chat_id=chat_id, title=title, status='accepted' if called else 'unknown')
    for attempt in range(max(1, attempts)):
        if attempt:
            await asyncio.sleep(retry_delay)
        try:
            member = await asyncio.wait_for(bot.get_chat_member(chat_id, uid), timeout=5)
        except Exception as exc:
            # 封禁 API 已被接受，只是这次回查失败：保留 accepted（未证实），
            # 不把网络抖动写成“封禁未确认/失败”。
            row.update(stage='ban_verify',
                       error_type='not_member' if member_absent(exc) else type(exc).__name__)
            continue
        until = getattr(member, 'until_date', None)
        permanent = hasattr(member, 'until_date') and (
            until is None or until == 0 or (hasattr(until, 'timestamp') and until.timestamp() == 0))
        if getattr(member, 'status', None) == 'kicked' and permanent:
            return dict(chat_id=chat_id, title=title, status='confirmed')
        row.update(status='unknown', stage='ban_verify', error_type='state_not_permanent_ban')
    if row['status'] != 'confirmed':
        note_unconfirmed_ban(chat_id, row.get('error_type'))
        logger.info('封禁状态回查未确认 chat=%s user=%s stage=%s error=%s attempts=%s',
                    chat_id, uid, row.get('stage'), row.get('error_type'), attempts)
    return row


_ABSENT_MARKERS = ('user not found', 'user_not_participant', 'user is not a participant',
                   'member not found', 'participant_id_invalid')


def member_absent(exc):
    """True when Telegram reports the account is not (or no longer) in the chat.

    Banning someone who never joined the group still works, but reading the state
    back fails with this error.  Reporting it as ``unknown`` made cross-group
    sample bans look broken ("未确认"), when in fact the user simply is not there.
    """
    text = str(exc or '').lower()
    return any(marker in text for marker in _ABSENT_MARKERS)


def action_error(exc):
    """Timeout/network failure is ambiguous; an explicit API rejection is not."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    if names & {'BadRequest', 'Forbidden', 'RetryAfter'}:
        return 'failed'
    return 'unknown' if names & {'TimeoutError', 'TimedOut', 'NetworkError', 'ConnectionError'} else 'failed'


async def refresh_action_result(bot, result, uid, *, timeout=5):
    """Refresh per-chat state without repeating the moderation action."""
    if not isinstance(result, ActionResult):
        return result

    rows = [dict(row) for row in result.rows]
    slots = asyncio.Semaphore(8)

    async def refresh(row):
        if row.get('status') == 'skipped':
            row['current_state'] = 'skipped'
            return
        async with slots:
            try:
                member = await asyncio.wait_for(
                    bot.get_chat_member(row['chat_id'], uid), timeout=timeout)
            except Exception as exc:
                if member_absent(exc):
                    row['current_state'] = 'not_member'
                else:
                    row.update(current_state='unknown', current_state_error=type(exc).__name__)
                return

        status = getattr(member, 'status', None)
        if result.action == 'ban':
            until = getattr(member, 'until_date', None)
            permanent = hasattr(member, 'until_date') and (
                until is None or until == 0
                or (hasattr(until, 'timestamp') and until.timestamp() == 0))
            if status == 'kicked' and permanent:
                row['current_state'] = 'banned'
            elif status == 'kicked' and not hasattr(member, 'until_date'):
                row.update(current_state='unknown', current_state_error='ban_duration_unavailable')
            elif status == 'kicked':
                row['current_state'] = 'not_permanently_banned'
            elif status in ('left', 'member', 'administrator', 'creator', 'restricted'):
                row['current_state'] = 'not_banned'
            else:
                row.update(current_state='unknown', current_state_error='unsupported_member_status')
        elif result.action == 'unban':
            if status in ('left', 'member', 'administrator', 'creator', 'restricted'):
                row['current_state'] = 'not_banned'
            elif status == 'kicked':
                row['current_state'] = 'still_banned'
            else:
                row.update(current_state='unknown', current_state_error='unsupported_member_status')
        else:
            return

    await asyncio.gather(*(refresh(row) for row in rows))
    refreshed = ActionResult(result.action, rows, notes=result.notes)
    if type(getattr(result, 'state_committed', None)) is bool:
        refreshed.state_committed = result.state_committed
    return refreshed
