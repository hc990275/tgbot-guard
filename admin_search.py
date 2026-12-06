"""Read-only, allowlisted admin search. No filesystem discovery or config dumps."""
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import threading
import unicodedata

from log_view import _iter_blocks, _parse_record

CATEGORIES = {'keywords': '词库', 'learning': '自动沉淀', 'people': '名单与人员',
              'groups': '群组', 'settings': '设置与规则', 'logs': '保留日志', 'features': '功能入口'}
PAGES = {'overview': '运行大盘 主机监控 受控群组 CPU 内存', 'keywords': '词库工作台 正式词库 自动沉淀 免审与表情 规则与提示词',
         'settings': '风控设置 AI服务商 转发策略 时限与存证 账号与安全',
         'blacklist': '全网黑名单 封禁名单', 'god_blacklist': '杀神黑名单 上游同步',
         'broadcast': '跨群广播 消息分发 选择群组', 'logs': '运行日志 错误 审核记录 下载日志'}
LIBRARIES = {'keywords': '广告拦截词', 'phrases': '自进化短语', 'whitelist_keywords': '免审词',
             'name_keywords': '昵称词', 'bio_keywords': '简介词'}
KINDS = {'phrase': '自进化短语', 'ad_keyword': '广告秒封词', 'name': '昵称词', 'bio': '简介词'}
# Only searchable values in these fields are safe, useful scalar settings.
SETTINGS = {
    'ai_model': ('AI 审核模型', 'ai'), 'ai_timeout': ('模型请求超时 秒', 'ai'),
    'ai_retries': ('模型请求重试次数', 'ai'), 'ua_profile': ('全局 UA 兼容请求头', 'ai'),
    'allow_member_forwards': ('允许成员转发', 'forwarding'),
    'block_non_member_forwards': ('拦截外部频道身份转发', 'forwarding'),
    'delete_forwards': ('拦截所有转发', 'forwarding'), 'check_avatar': ('头像审核开关', 'forwarding'),
    'mute_seconds': ('临时禁言时长 秒', 'limits'), 'challenge_timeout': ('答题复核时限 秒', 'limits'),
    'notice_ttl': ('通知自动撤回时长 秒', 'limits'), 'god_sync_interval': ('杀神同步间隔', 'limits'),
    'log_channel': ('存证记录群或频道', 'limits'), 'admin_tg_id': ('超级管理员 Telegram ID', 'security'),
}
PRIVATE_SETTINGS = {'bot_token': 'Telegram Bot Token', 'web_password': '后台登录密码',
                    'public_url': '后台访问地址 PUBLIC_URL'}
POLICIES = {'discussion': '讨论反诈豁免正则', 'tool': '收款工具组合规则', 'crime': '行为组合规则',
            'recruit': '招募组合规则', 'reward': '报酬组合规则', 'profile_trigger': '简介补查触发正则',
            'text_prompt': '消息 AI 审核提示词', 'profile_prompt': '资料 AI 审核提示词',
            'router_prompt': '资料补查路由提示词', 'bot_checks': '外部机器人结构检查'}


def text(value):
    if isinstance(value, bool): return '开启 true' if value else '关闭 false'
    if not isinstance(value, (str, int, float)): return ''
    return str(value).encode('utf-8', errors='replace').decode('utf-8')


def normalize(value):
    return ' '.join(unicodedata.normalize('NFKC', text(value)).casefold().split())


def make_redactor(config):
    values = [config.get(k) for k in ('bot_token', 'ai_api_key', 'web_password', 'web_secret')]
    values += [p.get('api_key') for p in config.get('ai_providers', []) if isinstance(p, dict)]
    secrets = sorted({v for v in values if isinstance(v, str) and v}, key=len, reverse=True)
    def redact(value):
        value = text(value)
        for secret in secrets: value = value.replace(secret, '[凭据已排除]')
        value = re.sub(r'(?s)-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----', '[私钥已排除]', value)
        value = re.sub(r'\b\d{6,}:[A-Za-z0-9_-]{20,}|\bsk-[A-Za-z0-9_-]{16,}', '[凭据已排除]', value)
        value = re.sub(r'(?i)Bearer\s+[^\s,;]+', '[认证头已排除]', value)
        value = re.sub(r'(?i)https?://[^\s/@:]+:[^\s/@]+@\S+', '[认证地址已排除]', value)
        value = re.sub(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', '[邮箱已排除]', value)
        value = re.sub(r'(?im)^.*(?:password|passwd|secret|api[_ -]?key|access[_-]?token|bot[_-]?token|cookie|authorization|密码|密钥)\s*[:=：].*$', '[敏感行已排除]', value)
        return value
    return redact


def identifier(kind, key):
    return hashlib.sha256((kind + '\0' + text(key)).encode()).hexdigest()[:24]


def excerpt(value, terms, size=160):
    # Search full allowlisted content, return only a bounded matching context.
    folded = value.casefold()
    positions = [folded.find(term) for term in terms if folded.find(term) >= 0]
    start = max(0, min(positions, default=0) - 45)
    return ('…' if start else '') + value[start:start + size] + ('…' if start + size < len(value) else '')


class LogWindow:
    """Explicit retained filenames only; bounded tail snapshots, never arbitrary paths."""
    MAX_BYTES = 4 * 1024 * 1024
    NAMES = ('bot_runtime.log', 'bot_runtime.log.1', 'bot_runtime.log.2', 'bot_runtime.log.3')

    def __init__(self, root):
        self.root = Path(root); self._signature = None; self._records = []; self._scope = {}
        self._lock = threading.Lock()

    def read(self):
        with self._lock:
            signature = []
            for name in self.NAMES:
                path = self.root / name
                if path.is_symlink(): continue
                try:
                    stat = path.stat(); signature.append((name, stat.st_size, stat.st_mtime_ns))
                except FileNotFoundError: continue
            if signature == self._signature: return self._records, dict(self._scope)
            records = []; truncated = False; unreadable = False
            for name, size, _ in signature:
                path = self.root / name
                try:
                    with path.open('rb') as stream:
                        if size > self.MAX_BYTES:
                            stream.seek(size - self.MAX_BYTES); stream.readline(); truncated = True
                        raw = stream.read(self.MAX_BYTES).decode('utf-8', errors='replace')
                except OSError: unreadable = True; continue
                for sequence, block in enumerate(_iter_blocks(raw.splitlines())):
                    record = _parse_record(sequence, block)
                    records.append((name, record))
            stamps = [r['timestamp'] for _, r in records if r['timestamp']]
            scope = {'files': [name for name, _, _ in signature], 'records': len(records),
                     'from': min(stamps, default=''), 'to': max(stamps, default=''),
                     'truncated': truncated, 'unreadable': unreadable, 'max_bytes_per_file': self.MAX_BYTES,
                     'note': '仅搜索当前保留的4个日志文件，每文件最多4MiB；不含已删除、压缩或更早日志。'}
            self._signature, self._records, self._scope = signature, records, scope
            return records, dict(scope)


def entries(snapshot, redact, logs=()):
    def item(category, kind, key, title, path, body, target):
        return {'id': identifier(kind, key), 'category': category, 'kind': kind,
                'title': redact(title)[:140], 'path': path, '_body': redact(body), 'target': target}
    cfg = snapshot['config']
    for pane, label in PAGES.items():
        yield item('features', 'feature', pane, label.split()[0], '管理后台 › ' + label.split()[0], label,
                   {'type': 'feature', 'pane': pane})
    for field, label in LIBRARIES.items():
        for word in cfg.get(field, []):
            if not isinstance(word, str) or not word.strip() or redact(word) != word: continue
            yield item('keywords', 'word', field + '\0' + word, word, '词库工作台 › 正式词库 › ' + label,
                       word + '\n' + label, {'type': 'word', 'field': field, 'word': word})
    for entry in snapshot.get('learning', {}).get('entries', []):
        kind, word = text(entry.get('kind')), text(entry.get('word'))
        if not word or redact(word) != word: continue
        label = KINDS.get(kind, '其他旧类型')
        yield item('learning', 'learning', kind + '\0' + word, word, '词库工作台 › 自动沉淀 › ' + label,
                   ' '.join([word, label, '已入库' if entry.get('promoted') else '待晋升', text(entry.get('source')), text(entry.get('hits'))]),
                   {'type': 'learning', 'kind': kind, 'word': word})
    for kind, source, label, pane in [('ban', snapshot.get('banned', {}), '全网黑名单', 'blacklist'),
                                     ('god', snapshot.get('god', {}), '杀神黑名单库', 'god_blacklist')]:
        for uid, entry in source.items():
            if not isinstance(entry, dict) or not re.fullmatch(r'-?\d{1,20}', str(uid)): continue
            fields = [text(uid)] + [text(entry.get(key)) for key in ('username', 'full_name', 'reason', 'info', 'chat_title', 'chat_id', 'banned_at')]
            yield item('people', kind, str(uid), label + ' · ' + str(uid), label, '\n'.join(fields),
                       {'type': kind, 'pane': pane, 'uid': str(uid)})
    for uid, note in snapshot.get('fast_track', {}).items():
        if not re.fullmatch(r'\d{1,20}', str(uid)): continue
        yield item('people', 'fast', str(uid), '免审名单 · ' + str(uid), '词库工作台 › 免审与表情 › 加速免审名单',
                   str(uid) + '\n' + text(note), {'type': 'fast', 'uid': str(uid)})
    for uid in cfg.get('trusted', []):
        if not re.fullmatch(r'\d{1,20}', str(uid)): continue
        yield item('people', 'trusted', str(uid), '全局信任账号 · ' + str(uid), '词库工作台 › 免审与表情 › 全局信任账号',
                   str(uid) + ' trusted 全局信任 免审核 非管理员', {'type': 'trusted', 'uid': str(uid)})
    for entry in snapshot.get('emoji', {}).get('blocked', []):
        uid = text(entry.get('id'))
        if not re.fullmatch(r'\d{1,25}', uid): continue
        yield item('people', 'emoji', uid, '违规表情 · ' + uid, '词库工作台 › 免审与表情 › 违规表情',
                   uid + '\n' + text(entry.get('note')), {'type': 'emoji', 'uid': uid})
    for cid, entry in snapshot.get('groups', {}).items():
        if not isinstance(entry, dict) or not re.fullmatch(r'-?\d{1,20}', str(cid)): continue
        title = text(entry.get('title'))
        yield item('groups', 'group', str(cid), title or str(cid), '运行大盘 › 受控群组',
                   '\n'.join([str(cid), title, text(entry.get('reason')), '已开启' if entry.get('enabled') else '已停用']),
                   {'type': 'group', 'pane': 'overview', 'uid': str(cid)})
    sections = {'ai': 'AI服务商', 'forwarding': '转发策略', 'limits': '时限与存证', 'security': '账号与安全'}
    for name, (label, section) in SETTINGS.items():
        yield item('settings', 'setting', name, label, '风控设置 › ' + sections[section], label + '\n' + text(cfg.get(name)),
                   {'type': 'setting', 'section': section, 'field': name})
    for name, label in PRIVATE_SETTINGS.items():
        yield item('settings', 'setting', name, label, '风控设置 › 账号与安全', label + '（仅搜索名称，不索引值）',
                   {'type': 'setting', 'section': 'security', 'field': name})
    for provider in cfg.get('ai_providers', []):
        if not isinstance(provider, dict): continue
        # Never serialize the whole provider; exclude API key, base URL and credentials.
        pid = text(provider.get('id')); label = text(provider.get('name'))
        if not pid or redact(pid) != pid: continue
        yield item('settings', 'provider', pid, 'AI 服务商 · ' + label, '风控设置 › AI 服务商',
                   label + '\n' + text(provider.get('model')), {'type': 'provider', 'uid': pid})
    for field, label in POLICIES.items():
        yield item('settings', 'policy', field, label, '词库工作台 › 规则与提示词 › 组合与AI策略',
                   label + '\n' + text(cfg.get('ad_policy', {}).get(field)), {'type': 'policy', 'field': 'policy_' + field})
    for field, label in [('text', '正文正则规则'), ('compact', '压缩文本正则规则'), ('buttons', '按钮引流词')]:
        rows = cfg.get('ad_rules', {}).get(field, [])
        body = '\n'.join(' | '.join(text(v) for v in row) if isinstance(row, (list, tuple)) else text(row) for row in rows)
        yield item('settings', 'rule', field, label, '词库工作台 › 规则与提示词 › 文本检测规则',
                   label + '\n' + body, {'type': 'rule', 'field': 'ad_rules_' + field})
    for field, label in [('promo_links', '处置通知附加按钮'), ('promo_links_enabled', '附加按钮开关')]:
        # Button labels can be searched; URLs are not indexed.
        value = '\n'.join(text(row.get('text') or row.get('label')) for row in cfg.get(field, []) if isinstance(row, dict)) if field == 'promo_links' else text(cfg.get(field))
        yield item('settings', 'promo', field, label, '词库工作台 › 规则与提示词 › 通知按钮',
                   label + '\n' + value, {'type': 'promo', 'field': field})
    for trace in snapshot.get('traces', []):
        key = trace['id']
        yield item('logs', 'trace', key, '消息处理过程 · ' + str(trace.get('message_id')), '业务健康 › 消息处理过程',
                   ' '.join(text(trace.get(field)) for field in ('id', 'update_id', 'chat_id', 'message_id', 'user_id', 'message_type', 'review_status', 'verdict')),
                   {'type': 'trace', 'uid': key})
    for filename, record in logs:
        raw = redact(record['raw'])
        yield item('logs', 'log', raw, record['timestamp'] + ' · ' + record['verdict'], '保留日志 › ' + filename,
                   raw, {'type': 'log'})


def search(snapshot, query, category='all', offset=0, logs=(), scope=None):
    terms = normalize(query).split()
    redact = make_redactor(snapshot['config'])
    found = []; counts = Counter()
    for entry in entries(snapshot, redact, logs):
        searchable = normalize(entry['title'] + '\n' + entry['path'] + '\n' + entry['_body'])
        if not all(term in searchable for term in terms): continue
        counts[entry['category']] += 1
        if category != 'all' and entry['category'] != category: continue
        entry['snippet'] = excerpt(entry.pop('_body'), terms)
        found.append(entry)
    return {'ok': True, 'results': found[offset:offset + 20], 'total': len(found), 'offset': offset,
            'limit': 20, 'counts': {key: counts[key] for key in CATEGORIES}, 'categories': CATEGORIES,
            'log_scope': scope or {}, 'unavailable': snapshot.get('unavailable', [])}


def resolve(snapshot, key, logs=()):
    redact = make_redactor(snapshot['config'])
    for entry in entries(snapshot, redact, logs):
        if entry['id'] == key:
            body = entry.pop('_body'); entry['snippet'] = body[:2500]
            return entry
    return None
