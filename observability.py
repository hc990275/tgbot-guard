"""Bounded, metadata-only moderation traces; never persist message bodies/secrets."""
import asyncio
from collections import Counter
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import logging
from pathlib import Path
import threading
import time
import uuid

from env_config import atomic_write
from review_diagnostics import message_type, profile_metadata

logger = logging.getLogger(__name__)
_current = ContextVar('moderation_trace', default=None)
_store = None
MAX_TRACES = 10000
MAX_EVENTS = 50000
RETENTION = 24 * 3600


def trace_id(update_id, chat_id, message_id):
    return hashlib.sha256(f'{update_id}:{chat_id}:{message_id}'.encode()).hexdigest()[:24]


def digest_review_excluded(row):
    return (row.get('review_status') in ('in_progress', 'incomplete', 'insufficient')
            or row.get('verdict') in ('广告', '黑名单命中', '未授权机器人', '待复核'))


def _digest_deleted_messages(events):
    return {(event['chat_id'], event['message_id']) for event in events
            if event.get('category') == 'action' and event.get('stage') == 'deleteMessage'
            and event.get('status') == 'api_accepted'
            and type(event.get('chat_id')) is int and type(event.get('message_id')) is int}


class Store:
    def __init__(self, root, clock=time.time):
        self.path = Path(root) / 'review_traces.json'
        self.clock = clock
        self.lock = threading.RLock()
        self.traces = {}
        self.system = []
        self.dirty = False
        self.flush_task = None
        self.persistence_error = False
        self.started = self.clock()
        self.last_pruned = 0
        self.restored = False
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text('utf-8'))
                if data.get('schema') != 1: raise ValueError('schema')
                self.traces = {item['id']: item for item in data.get('traces', []) if isinstance(item, dict)}
                self.system = data.get('system', [])
                for item in self.traces.values():
                    if item.get('review_status') == 'in_progress':
                        item['review_status'] = 'incomplete'
                        item['events'].append({'at': self.clock(), 'category': 'failure', 'stage': 'process_recovery',
                                               'status': 'incomplete', 'failure_code': 'process_interrupted'})
                self.restored = True
            except Exception:
                self.persistence_error = True
                logger.warning('处理追踪历史读取失败，仅使用当前进程数据')
        self.prune()

    def prune(self):
        cutoff = self.clock() - RETENTION
        self.traces = {key: value for key, value in self.traces.items() if value.get('received_at', 0) >= cutoff}
        if len(self.traces) > MAX_TRACES:
            self.traces = dict(sorted(self.traces.items(), key=lambda x: x[1]['received_at'])[-MAX_TRACES:])
        self.system = [item for item in self.system if item.get('at', 0) >= cutoff][-2000:]
        # Per trace256 events bounds size even for repeated cross-group actions.
        for trace in self.traces.values():
            if len(trace['events']) > 256:
                trace['events'] = trace['events'][-256:]; trace['truncated'] = True
        total = sum(len(item['events']) for item in self.traces.values())
        if total > MAX_EVENTS:
            for key in sorted(self.traces, key=lambda key: self.traces[key]['received_at']):
                if total <= MAX_EVENTS: break
                total -= len(self.traces.pop(key)['events'])

    def receive(self, update, *, include_private=False):
        msg = getattr(update, 'effective_message', None)
        chat = getattr(update, 'effective_chat', None)
        allowed = ('group', 'supergroup', 'private') if include_private else ('group', 'supergroup')
        if not chat or getattr(chat, 'type', '') not in allowed: return None
        uid = getattr(update, 'update_id', None)
        mid = getattr(msg, 'message_id', None)
        # Membership updates have no message id; explicitly distinguish them.
        private_command = getattr(chat, 'type', '') == 'private'
        key = uuid.uuid4().hex[:24] if private_command else trace_id(uid, chat.id, mid)
        with self.lock:
            if key not in self.traces:
                self.traces[key] = {'id': key, 'update_id': None if private_command else uid,
                    'chat_id': None if private_command else chat.id,
                    'message_id': None if private_command else mid,
                    'user_id': None if private_command else getattr(getattr(update, 'effective_user', None), 'id', None),
                    'message_type': '私聊管理命令' if private_command else message_type(msg) if msg else '成员权限事件',
                    'received_at': self.clock(), 'review_status': 'not_reviewed', 'verdict': 'unknown',
                    'events': [], 'truncated': False}
                # effective_user on callbacks is the button actor, not the author
                # of the bot's message. Only real incoming user messages are purgeable.
                incoming = getattr(update, 'message', None) or getattr(update, 'edited_message', None)
                sender = getattr(incoming, 'from_user', None)
                if (not private_command and incoming is not None and not getattr(incoming, 'sender_chat', None)
                        and not getattr(incoming, 'new_chat_members', None)
                        and not getattr(incoming, 'left_chat_member', None)
                        and sender is not None and getattr(sender, 'is_bot', True) is False
                        and type(getattr(sender, 'id', None)) is int):
                    self.traces[key]['sender_user_id'] = sender.id
                    sent = getattr(incoming, 'date', None)
                    if hasattr(sent, 'timestamp'):
                        self.traces[key]['message_sent_at'] = sent.timestamp()
                self.event(key, 'receive', 'received', 'accepted')
            return key

    def message_ids(self, chat_id, user_id):
        """Author-proven IDs only; old traces without provenance are not guessed."""
        with self.lock:
            cutoff = self.clock() - RETENTION
            return sorted({row['message_id'] for row in self.traces.values()
                           if row.get('chat_id') == chat_id and row.get('sender_user_id') == user_id
                           and row.get('received_at', 0) >= cutoff
                           and 0 <= self.clock() - row.get('message_sent_at', row.get('received_at', 0)) < 48 * 3600
                           and type(row.get('message_id')) is int and row['message_id'] > 0})

    def event(self, key, category, stage, status, **details):
        # All details come from fixed instrumentation fields, never arbitrary payload.
        permitted = ('error_type', 'method', 'chat_id', 'message_id', 'user_id', 'failure_code',
                     'actor_id', 'action', 'source', 'audit_chat_id', 'audit_message_id', 'is_ad')
        safe = {name: value for name, value in details.items() if name in permitted and
                 (value is None or type(value) in (bool, int, float) or isinstance(value, str) and len(value) <= 100)}
        for name in ('needs_profile', 'nickname_included', 'uses_nickname', 'profile_required', 'nickname_checked', 'bio_checked',
                     'text_violation', 'name_violation', 'bio_violation', 'combined_violation',
                     'reply_target_identified'):
            if name in details and (details[name] is None or type(details[name]) is bool):
                safe[name] = details[name]
        if details.get('profile_read_state') in ('read', 'cached', 'failed', 'not_read'):
            safe['profile_read_state'] = details['profile_read_state']
        safe.update(profile_metadata(details))
        if details.get('profile_state') in ('not_checked', 'no_bio', 'clear', 'ad', 'unknown', 'text_ad', 'rich_unreadable', 'profile_ad_review', 'insufficient'):
            safe['profile_state'] = details['profile_state']
        if details.get('profile_trigger') in ('identity_change', 'policy_trigger', 'empty_text', 'model_route',
                                              'router_unconfigured', 'fallback_router', 'text_ad', 'rich_unreadable', 'unknown', 'high_risk_text', 'text_review_incomplete'):
            safe['profile_trigger'] = details['profile_trigger']
        with self.lock:
            trace = self.traces.get(key) if key else None
            if trace and trace.get('message_type') == '私聊管理命令':
                for field in ('chat_id', 'message_id', 'user_id', 'actor_id',
                              'audit_chat_id', 'audit_message_id'):
                    safe.pop(field, None)
            event = {'at': self.clock(), 'category': category, 'stage': stage, 'status': status, **safe}
            if category == 'system': self.system.append(event)
            if key and key in self.traces:
                self.traces[key]['events'].append(event)
            elif category != 'system': return
            self.dirty = True
            if key in self.traces and len(self.traces[key]['events']) > 256:
                self.traces[key]['events'] = self.traces[key]['events'][-256:]
                self.traces[key]['truncated'] = True
            if self.clock() - self.last_pruned >= 30 or len(self.traces) > MAX_TRACES:
                self.prune(); self.last_pruned = self.clock()
        self.schedule_flush()

    def finish(self, key, status, verdict):
        with self.lock:
            if key not in self.traces: return
            self.traces[key]['review_status'] = status
            self.traces[key]['verdict'] = verdict
            self.traces[key]['finished_at'] = self.clock()
        self.event(key, 'review', 'summary', status)

    def schedule_flush(self):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError: return
        if self.flush_task is None or self.flush_task.done():
            self.flush_task = loop.create_task(self._delayed_flush())

    async def _delayed_flush(self):
        await asyncio.sleep(1)
        await asyncio.to_thread(self.flush)

    def flush(self):
        with self.lock:
            if not self.dirty: return
            try:
                atomic_write(self.path, json.dumps({'schema': 1, 'traces': list(self.traces.values()), 'system': self.system}, ensure_ascii=False))
                self.persistence_error = False; self.dirty = False
            except Exception:
                self.persistence_error = True
                logger.warning('处理追踪持久化失败；健康面板已标记')

    def detail(self, key):
        with self.lock:
            item = self.traces.get(key)
            if not item: return None
            return json.loads(json.dumps(item))

    def search_rows(self):
        with self.lock:
            return [{key: value for key, value in item.items() if key != 'events'} for item in self.traces.values()]

    def exclude_digest_update(self, update_id, chat_id, message_id):
        """Check the exact update after moderation, without scanning trace history."""
        with self.lock:
            row = self.traces.get(trace_id(update_id, chat_id, message_id), {})
            return (digest_review_excluded(row)
                    or (chat_id, message_id) in _digest_deleted_messages(row.get('events', ())))

    def digest_exclusions(self):
        """Snapshot group/message keys to omit, including late edits and review actions."""
        excluded = set()
        with self.lock:
            for row in self.traces.values():
                cid, mid = row.get('chat_id'), row.get('message_id')
                if type(cid) is int and type(mid) is int and digest_review_excluded(row):
                    excluded.add((cid, mid))
                excluded.update(_digest_deleted_messages(row.get('events', ())))
        return excluded

    def health(self):
        now = self.clock()
        with self.lock:
            self.prune()
            windows = {}
            for seconds in (300, 3600):
                rows = [item for item in self.traces.values() if now - seconds <= item['received_at'] <= now]
                statuses = Counter(item.get('review_status') for item in rows)
                events = [event for item in self.traces.values() for event in item['events'] if now-seconds <= event['at'] <= now]
                sys = [event for event in self.system if now-seconds <= event['at'] <= now]
                reasons = Counter(e.get('failure_code') for e in events if e['category'] == 'failure')
                actions = [e for e in events if e['category'] == 'action']
                pauses = Counter(e['source'] for e in sys if e['stage'] == 'group_pause')
                process_starts = sum(e['stage'] == 'process_start' for e in sys)
                windows[str(seconds)] = {'received': len(rows), 'review_completed': statuses['completed'],
                    'review_incomplete': statuses['incomplete'], 'exempt_or_skipped': statuses['skipped'],
                    'review_insufficient': statuses['insufficient'],
                    'not_reviewed': statuses['not_reviewed'], 'in_progress': statuses['in_progress'],
                    'review_completion_rate': round(100*statuses['completed']/(statuses['completed']+statuses['incomplete']), 1) if statuses['completed']+statuses['incomplete'] else None,
                    'incomplete_reasons': dict(reasons), 'action_failures': sum(e['status']=='failed' for e in actions),
                    'api_accepted': sum(e['status']=='api_accepted' for e in actions),
                    'verified_existing_bans': sum(e['status']=='verified_existing' for e in actions),
                    'group_pauses': dict(pauses), 'process_starts': process_starts,
                    'observed_restarts': sum(e['stage']=='process_restart' for e in sys),
                    'telegram_connections': sum(e['stage']=='telegram_connected' for e in sys),
                    'recent_trace_ids': [item['id'] for item in sorted(rows,key=lambda item:item['received_at'],reverse=True)[:10]]}
            return {'windows': windows, 'retention_hours': 24, 'retained_traces': len(self.traces),
                'max_traces': MAX_TRACES, 'persistence_error': self.persistence_error,
                'old_history_available': self.restored, 'process_started_at': self.started,
                'retained_since': min((item['received_at'] for item in self.traces.values()), default=None),
                'note': '仅统计上线后保留的结构化事件；API接受不代表回查确认。审核完成率=完成/(完成+未完成)，不含资料不足未送审/豁免/跳过/未进入审核。进程启动次数不冒充systemd重启计数。'}


def configure(root):
    global _store
    _store = Store(root)
    return _store


def process_started():
    if not _store: return
    if any(event.get('stage') == 'process_start' for event in _store.system):
        _store.event(None, 'system', 'process_restart', 'observed')
    _store.event(None, 'system', 'process_start', 'observed')


def current_id(): return _current.get()


def emit(category, stage, status, **details):
    if _store:
        _store.event(current_id(), category, stage, status, **details)


def receive(update, *, include_private=False):
    return _store.receive(update, include_private=include_private) if _store else None


def mark_review(status, verdict='unknown'):
    if _store and current_id(): _store.finish(current_id(), status, verdict)


def bind(key): return _current.set(key)
def reset(token): _current.reset(token)


def message_entry(fn, *, include_private=False):
    @wraps(fn)
    async def run(update, context, *args, **kwargs):
        key = receive(update, include_private=include_private)
        token = bind(key)
        try:
            return await fn(update, context, *args, **kwargs)
        except BaseException as exc:
            if isinstance(exc, Exception):
                emit('failure', 'handler', 'error', error_type=type(exc).__name__, failure_code='handler_error')
                mark_review('incomplete')
            raise
        finally:
            if _store and key:
                item = _store.detail(key)
                if item and item['review_status'] == 'in_progress':
                    _store.finish(key, 'skipped', '未进入完整内容审核或命中既定豁免')
            reset(token)
    return run


def command_entry(fn, name):
    """Bind management actions to a trace; name must be a fixed code label."""
    @wraps(fn)
    async def run(update, context, *args, **kwargs):
        emit('command', name, 'started')
        try:
            result = await fn(update, context, *args, **kwargs)
        except asyncio.CancelledError:
            emit('command', name, 'cancelled')
            raise
        except Exception as exc:
            emit('command', name, 'failed', error_type=type(exc).__name__)
            raise
        emit('command', name, 'returned')
        return result
    return message_entry(run, include_private=True)


def sync_stage(fn, name):
    @wraps(fn)
    def run(*args, **kwargs):
        try:
            result = fn(*args, **kwargs)
            hit = bool(result[0]) if isinstance(result, tuple) and result else bool(result)
            emit('stage', name, 'matched' if hit else 'not_matched')
            return result
        except Exception as exc:
            emit('failure', name, 'failed', error_type=type(exc).__name__, failure_code='stage_error')
            raise
    return run


class CorrelationFilter(logging.Filter):
    def filter(self, record):
        key = current_id()
        if key:
            record.msg = record.getMessage() + ' trace_id=' + key
            record.args = ()
        return True


def stage(fn, name, uncertain):
    @wraps(fn)
    async def run(*args, **kwargs):
        emit('stage', name, 'started')
        try:
            result = await fn(*args, **kwargs)
            status = 'unknown' if uncertain() else 'finished'
            emit('stage', name, status, is_ad=bool(result[0]) if isinstance(result, tuple) and result else None)
            return result
        except Exception as exc:
            emit('failure', name, 'failed', error_type=type(exc).__name__, failure_code='stage_error')
            raise
    return run
