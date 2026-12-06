"""Command discovery for Telegram's slash picker, private menu button and /help."""
import logging

from telegram import (BotCommand, BotCommandScopeAllChatAdministrators,
                      BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats,
                      BotCommandScopeChat, BotCommandScopeDefault, MenuButtonCommands)

logger = logging.getLogger(__name__)

# Only canonical commands are advertised. The existing handlers retain their aliases
# and enforce their own permissions; a menu is never an authorization check.
COMMON = (
    ('selfunban', '在私聊验证本人，申请解除所有受控群的限制'),
    ('help', '查看本会话可用的命令'),
    ('api', '查看公开情报接口'),
)
PRIVATE = (('start', '打开私聊首页与自助解封入口'),) + COMMON
GROUP_ADMIN = COMMON + (
    ('ban', '回复消息或指定用户 ID，全群封禁'),
    ('unban', '回复消息或指定用户 ID，执行管理员解封'),
    ('emoji', '回复消息检查表情 ID'),
    ('daily', '查看反广告日报'),
    ('sys', '查看服务运行指标'),
)
OWNER_PRIVATE = PRIVATE + GROUP_ADMIN[len(COMMON):] + (
    ('status', '查看风控系统状态'),
    ('model', '查看或切换审核模型'),
    ('whitelist', '查看免审词'),
    ('addwl', '添加免审词'),
    ('delwl', '删除免审词'),
    ('tail', '查看最近的运行日志'),
    ('sh', '超管私聊运维命令'),
)


def help_text(commands):
    return ('可用命令\n' + '\n'.join(f'/{name} — {label}' for name, label in commands)
            + '\n\n群内文字「瞅瞅」是查询入口；命令别名不在菜单重复列出。')


async def publish(bot, owner_id):
    scopes = [(BotCommandScopeDefault(), COMMON),
              (BotCommandScopeAllPrivateChats(), PRIVATE),
              (BotCommandScopeAllGroupChats(), COMMON),
              (BotCommandScopeAllChatAdministrators(), GROUP_ADMIN)]
    if isinstance(owner_id, int) and owner_id > 0:
        scopes.append((BotCommandScopeChat(owner_id), OWNER_PRIVATE))
    failures = 0
    for scope, commands in scopes:
        payload = [BotCommand(name, label) for name, label in commands]
        for lang in (None, 'zh'):
            try:
                if await bot.set_my_commands(payload, scope=scope, language_code=lang) is not True:
                    raise RuntimeError('setMyCommands not confirmed')
            except Exception as exc:
                failures += 1
                logger.warning('命令菜单同步未确认 scope=%s lang=%s error=%s',
                               scope.type, lang or 'default', type(exc).__name__)
    try:
        if await bot.set_chat_menu_button(menu_button=MenuButtonCommands()) is not True:
            raise RuntimeError('setChatMenuButton not confirmed')
    except Exception as exc:
        failures += 1
        logger.warning('私聊命令按钮同步未确认 error=%s', type(exc).__name__)
    if not failures:
        logger.info('Telegram 斜杠菜单与私聊命令按钮已同步')
    return not failures
