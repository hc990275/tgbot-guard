"""Bounded deletion of known message IDs, independent of banChatMember success."""
import asyncio


async def cleanup_messages(bot, chat_id, message_ids, *, timeout=20):
    ids = sorted({mid for mid in message_ids if type(mid) is int and mid > 0})
    result = dict(known=len(ids), accepted=0, failed=0, unknown=0)

    async def run():
        for offset in range(0, len(ids), 100):
            batch = ids[offset:offset + 100]
            try:
                if await bot.delete_messages(chat_id, batch) is not True:
                    raise RuntimeError('deleteMessages did not return True')
                result['accepted'] += len(batch)
            except Exception as exc:
                names = {kind.__name__ for kind in type(exc).__mro__}
                field = 'unknown' if names & {'TimeoutError', 'TimedOut', 'NetworkError', 'ConnectionError'} else 'failed'
                # A missing message is skipped by deleteMessages. A permission or
                # rate-limit rejection should not fan out into 100 individual calls.
                result[field] += len(batch)
                result['error_type'] = type(exc).__name__
                if names & {'Forbidden', 'RetryAfter', 'TimeoutError', 'TimedOut', 'NetworkError', 'ConnectionError'}:
                    return

    try:
        await asyncio.wait_for(run(), timeout=timeout)
    except TimeoutError:
        result['error_type'] = 'TimeoutError'
    result['unknown'] += len(ids) - sum(result[key] for key in ('accepted', 'failed', 'unknown'))
    return result
