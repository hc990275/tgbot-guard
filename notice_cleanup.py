"""One lifecycle for outgoing group messages; the configured audit sink is retained."""
import asyncio
import logging

logger = logging.getLogger(__name__)

class NoticeCleanup:
    def __init__(self, log_channel, ttl):
        self.log_channel, self.ttl = log_channel, ttl
        self.tasks = {}
        self._sink = None
        self._sink_ids = set()

    def _configured_sink(self):
        sink = str(self.log_channel() or '@s5ggjqr').strip().lower()
        if sink != self._sink:
            self._sink, self._sink_ids = sink, set()
        return sink

    def is_record_chat(self, chat, target=None):
        if not chat:
            return False
        get = chat.get if isinstance(chat, dict) else lambda key: getattr(chat, key, None)
        cid, username = get('id'), get('username')
        sink = self._configured_sink()
        matched = (str(cid) == sink or (isinstance(username, str) and '@' + username.lower() == sink)
                   or (target is not None and str(target).strip().lower() == sink))
        if matched and type(cid) is int:
            self._sink_ids.add(cid)
        return matched or (type(cid) is int and cid in self._sink_ids)

    async def observe(self, bot, endpoint, data, result):
        """Record sink identity; do NOT auto-schedule deletion.

        Auto-deletion is opt-in: only messages explicitly scheduled via
        ``delete_later()`` (notification warnings, command replies with
        ``delete_reply=True``) are timed. This prevents group reports
        (12:00 / 20:00) and any other persistent message
        from being silently deleted by the global transport hook.

        The hook still resolves the audit sink (``getChat`` / username)
        so that ``is_record_chat`` recognises messages sent via ``admin_cmd_reply`` etc.
        """
        if endpoint == 'getChat' and isinstance(result, dict):
            self.is_record_chat(result, data.get('chat_id'))
            return
        # Record sink identity from send responses so is_record_chat
        # recognises the audit channel even without a prior getChat.
        if endpoint.startswith('send') or endpoint.startswith('editMessage') \
                or endpoint in ('copyMessage', 'copyMessages', 'forwardMessage', 'forwardMessages'):
            for item in result if isinstance(result, (list, tuple)) else (result,):
                if isinstance(item, dict):
                    chat = item.get('chat')
                    if chat:
                        self.is_record_chat(chat, data.get('chat_id'))
            return

    def _schedule(self, cid, mid, delete, sec):
        key = (cid, mid)
        if key in self.tasks:
            return None  # Editing or a legacy helper must not duplicate/reset the timer.
        task = asyncio.create_task(self._delete(cid, mid, delete, sec))
        self.tasks[key] = task
        task.add_done_callback(lambda done: self.tasks.pop(key, None) if self.tasks.get(key) is done else None)
        return task

    async def delete_later(self, message, sec):
        """Opt-in auto-delete: only messages explicitly scheduled here get timed.

        The global ``observe()`` hook no longer auto-schedules deletion for
        every outgoing group message. Call this method (or the module-level
        ``delete_later`` in app.py) when a message must disappear after
        ``sec`` seconds — notification warnings, command replies with
        ``delete_reply=True``, etc.
        """
        chat = getattr(message, 'chat', None)
        if self.is_record_chat(chat):
            return
        cid = getattr(chat, 'id', None) or getattr(message, 'chat_id', 0)
        if self.is_record_chat({'id': cid}):
            return
        mid = getattr(message, 'message_id', 0)
        # Existing private-chat helpers retain their previous behavior; the global
        # transport rule only applies to groups, not to every private conversation.
        if type(cid) is int and type(mid) is int and mid > 0:
            task = self._schedule(cid, mid, message.delete, sec)
            if task is not None:
                await task

    async def _delete(self, cid, mid, delete, sec):
        await asyncio.sleep(max(0, float(sec)))
        for attempt in range(2):
            # Recheck after waiting: hot-reloading the sink must protect pending jobs.
            if self.is_record_chat({'id': cid}):
                return
            try:
                if await delete() is not True:
                    raise RuntimeError('deleteMessage did not return True')
                logger.debug('定时撤回成功 chat=%s message=%s attempt=%s', cid, mid, attempt + 1)
                return
            except Exception as exc:
                logger.warning('定时撤回%s chat=%s message=%s error=%s',
                               '失败，2秒后重试' if not attempt else '最终失败，已放弃',
                               cid, mid, type(exc).__name__)
                if not attempt:
                    await asyncio.sleep(2)

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
