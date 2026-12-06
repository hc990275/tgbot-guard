"""Observe actual Bot API responses without logging request bodies or credentials."""
import logging
from telegram.ext import ExtBot
import observability as traces

logger = logging.getLogger(__name__)

ACTIONS = {'deleteMessage', 'deleteMessages', 'banChatMember', 'restrictChatMember',
           'unbanChatMember', 'banChatSenderChat', 'unbanChatSenderChat'}


class TraceBot(ExtBot):
    __slots__ = ('notice_cleanup',)

    def __init__(self, *args, notice_cleanup=None, **kwargs):
        super().__init__(*args, **kwargs)
        with self._unfrozen():
            self.notice_cleanup = notice_cleanup

    async def shutdown(self):
        if self.notice_cleanup is not None:
            await self.notice_cleanup.close()
        await super().shutdown()

    async def _do_post(self, endpoint, data, **kwargs):
        selected = endpoint in ACTIONS
        try:
            result = await super()._do_post(endpoint, data, **kwargs)
        except Exception as exc:
            if selected:
                traces.emit('action', endpoint, 'failed', method=endpoint,
                            chat_id=data.get('chat_id'), user_id=data.get('user_id'),
                            message_id=data.get('message_id'), error_type=type(exc).__name__)
            raise
        if selected:
            traces.emit('action', endpoint, 'api_accepted' if result is True else 'failed',
                        method=endpoint, chat_id=data.get('chat_id'), user_id=data.get('user_id'),
                        message_id=data.get('message_id'))
        if self.notice_cleanup is not None:
            try:
                await self.notice_cleanup.observe(self, endpoint, data, result)
            except Exception as exc:
                # A successful send must never be retried because scheduling failed.
                logger.warning('通知撤回任务未建立 method=%s error=%s', endpoint, type(exc).__name__)
        return result
