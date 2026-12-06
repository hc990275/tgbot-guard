# -*- coding: utf-8 -*-
"""Per-group opt-in, owner commands, and live permission checks.
强化版：防网络抖动误关停，长效权限缓存与优雅自愈
"""
import asyncio
import json
import logging
from env_config import atomic_write
import observability

logger = logging.getLogger(__name__)


class GroupControl:
    def __init__(self, path):
        self.path = path
        self.states = json.loads(path.read_text('utf-8')) if path.exists() else {}
        self.generation = 0
        self.lock = asyncio.Lock()
        self.on_pause = None
        self._rights_cache = {}
        self._rights_ttl = 180  # 延长缓存至 3 分钟，避免高频请求 Telegram 触发限频与 502

    def enabled(self, chat_id):
        return bool(self.states.get(str(chat_id), {}).get('enabled', False))

    def set(self, chat_id, enabled, reason='', title=''):
        self.generation += 1
        cid_str = str(chat_id)
        curr = self.states.get(cid_str, {})
        # 保留原有的关键字段（如 invite_link, username 等），避免被空值覆盖
        updated = dict(curr)
        updated['enabled'] = bool(enabled)
        if reason:
            updated['reason'] = reason
        if title:
            updated['title'] = title
        elif not updated.get('title'):
            updated['title'] = curr.get('title', '')

        self.states[cid_str] = updated
        self.save()

    def save(self):
        atomic_write(self.path, json.dumps(self.states, ensure_ascii=False, indent=2))

    def forget(self, chat_id):
        """移除本地受控状态与权限缓存（机器人已退出/被移出时使用）。"""
        self.states.pop(str(chat_id), None)
        self._rights_cache.pop(chat_id, None)
        self.generation += 1
        self.save()

    def prune_non_groups(self):
        """群组/超级群/频道 ID 恒为负；正数条目不可能来自群组，启动时清掉。

        这些条目来自早期版本把私聊写进受控列表的历史遗留，保留它们只会让
        退出/检测在 Telegram 侧得到 BadRequest，无法自愈。
        """
        removed = {}
        for raw, _state in list(self.states.items()):
            try:
                cid = int(raw)
            except (TypeError, ValueError):
                self.states.pop(raw, None)
                removed[raw] = 'invalid-id'
                continue
            if cid >= 0:
                self.states.pop(raw, None)
                removed[raw] = 'not-a-group'
        if removed:
            self.generation += 1
            self.save()
        return removed

    async def rights(self, bot, chat_id, fresh=False):
        import time
        now = time.monotonic()
        cached = self._rights_cache.get(chat_id)
        if not fresh and cached and now - cached[0] < self._rights_ttl:
            return cached[1]
        try:
            member = await bot.get_chat_member(chat_id, bot.id)
            allowed = (member.status in ('administrator', 'creator')
                       and (member.status == 'creator' or
                            (getattr(member, 'can_delete_messages', False) and getattr(member, 'can_restrict_members', False))))
            self._rights_cache[chat_id] = (now, allowed)
            return allowed
        except Exception as e:
            # A failed request is not a permission verdict. Never persist a pause
            # from exception text, including wrapped/empty ConnectError messages.
            logger.warning("群 %s 权限检查未完成 error=%s；保留启停状态，不判定撤权", chat_id, type(e).__name__)
            if not fresh and cached and cached[1] is True:
                return True
            return None

    async def pause(self, bot, chat_id, reason):
        was_enabled = self.enabled(chat_id)
        self.set(chat_id, False, reason)
        if was_enabled:
            observability.emit('system', 'group_pause', 'paused', chat_id=chat_id,
                               source='manual' if reason == '管理员主动关闭' else 'permission_confirmed')
        logger.info("⏸ 群 %s 群管已被安全暂停，原因: %s", chat_id, reason)
        if was_enabled and self.on_pause:
            try:
                await self.on_pause(bot, chat_id)
            except Exception as e:
                logger.debug("on_pause 回调异常: %s", e)

    async def active(self, bot, chat_id):
        if not self.enabled(chat_id):
            return False
        # 权限自检：若无网络波动且确凿丧失管理权，才安全挂起
        has_rights = await self.rights(bot, chat_id)
        if has_rights is False:
            await self.pause(bot, chat_id, '权限查询确认：机器人非管理员或缺少删除/限制成员权限')
            return False
        # Unknown probes skip this operation without changing persisted opt-in.
        return has_rights is True

    async def command(self, update, context, owner_id):
        msg = update.message
        if not msg or msg.chat.type not in ('group', 'supergroup'):
            return False
        text = (msg.text or '').strip()
        if text not in ('开启群管', '关闭群管', '群管状态'):
            return False
        if not msg.from_user or msg.from_user.id != owner_id or msg.sender_chat:
            return True  # 仅限配置的 owner_id 触发核心指令
        async with self.lock:
            if text == '开启群管':
                rights = await self.rights(context.bot, msg.chat.id, fresh=True)
                if rights is None:
                    await msg.reply_text('暂时无法核实机器人管理权限，启停状态保持不变，请稍后重试。')
                elif rights is False:
                    await self.pause(context.bot, msg.chat.id, '开启检查确认：缺少管理权限')
                    await msg.reply_text('无法开启：请先授予机器人管理员权限，并开启「删除消息」和「封禁用户」权限。')
                else:
                    self.set(msg.chat.id, True, '管理员主动开启', title=msg.chat.title or '')
                    await msg.reply_text(f'✅ 本群「{msg.chat.title or msg.chat.id}」群管已开启，进入实时守护状态！')
            elif text == '关闭群管':
                logger.info('群管主动关闭 chat=%s actor_id=%s message_id=%s',
                            msg.chat.id, msg.from_user.id, getattr(msg, 'message_id', None))
                await self.pause(context.bot, msg.chat.id, '管理员主动关闭')
                await msg.reply_text('⏸ 本群群管已关闭，不再进行广告拦截与自动处置。')
            else:
                is_act = await self.active(context.bot, msg.chat.id)
                await msg.reply_text('当前群管状态：' + ('🟢 实时守护中' if is_act else '⚪ 已关闭'))
        return True

    async def membership(self, update, context):
        change = update.my_chat_member
        if not change:
            return
        self._rights_cache.pop(change.chat.id, None)
        # 私聊/频道等非群组会话不纳入受控群组列表；顺手清掉历史误存条目
        if getattr(change.chat, 'type', '') not in ('group', 'supergroup'):
            if self.states.pop(str(change.chat.id), None) is not None:
                self.generation += 1
                self.save()
            return
        member = change.new_chat_member
        if member.status in ('left', 'kicked'):
            logger.info('机器人已退出或被移出群 chat=%s status=%s，移除本地受控状态',
                        change.chat.id, member.status)
            self.forget(change.chat.id)
            return
        valid = (member.status in ('administrator', 'creator') and
                 (member.status == 'creator' or (getattr(member, 'can_delete_messages', False) and getattr(member, 'can_restrict_members', False))))
        if not valid:
            logger.info('群管权限事件 chat=%s actor_id=%s status=%s delete=%s restrict=%s',
                        change.chat.id, getattr(getattr(change, 'from_user', None), 'id', None),
                        member.status, getattr(member, 'can_delete_messages', None),
                        getattr(member, 'can_restrict_members', None))
            await self.pause(context.bot, change.chat.id, '成员权限事件确认：机器人被撤权、降级或移出')
        else:
            # 若重新获得权限且原本处于开启意向，即时刷新缓存
            self._rights_cache[change.chat.id] = (0, True)
