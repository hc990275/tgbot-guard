"""Task-local, bounded review failures. Never store message bodies or credentials."""
from contextvars import ContextVar

_failures = ContextVar('review_failures', default=())
LABELS = {
    'content_insufficient': '内容不足，无法完成文字审核',
    'profile_insufficient': '资料不足，未送审',
    'profile_read_failed': '资料读取失败',
    'profile_ad_review': '昵称或简介存在独立违规证据，当前消息未判广告，待人工复核',
    'profile_review_failed': '资料审核或处置流程异常',
    'model_request_failed': '模型请求失败',
    'invalid_response': '模型返回格式错误',
    'evidence_mismatch': '模型证据与原文不符',
    'policy_missing': '审核提示词未配置',
    'safety_filter': '上游安全过滤，未得到审核结论',
    'rich_unreadable': '富文本结构无法读取',
}
DETAIL_LABELS = {
    'evidence_missing': '模型未返回可用的原文证据',
    'evidence_too_short': '模型原文证据不足4个有效字符',
    'evidence_not_in_source': '模型证据不在昵称或简介的连续原文中',
    'nickname_usage_missing': '模型未声明是否依赖昵称，未采用广告结论',
    'nickname_evidence_invalid': '昵称组合判定缺少可验证的当前昵称原文证据',
    'profile_text_too_short': '昵称与简介有效文字太少，未取得足够资料，未请求模型',
    'empty_text': '消息没有可审核文字（贴纸/图片等无文本消息）',
    'text_too_short': '有效文字不足2个字符，无法完成文字审核',
}


def reset():
    return _failures.set(())


def restore(token):
    _failures.reset(token)


def record(code, stage, error=''):
    entry = (code, stage, str(error)[:80])
    current = _failures.get()
    if entry not in current:
        _failures.set((current + (entry,))[-12:])


def snapshot():
    return _failures.get()


def message_type(msg):
    if msg is None:
        return '未知（无消息对象）'
    kinds = []
    for field, label in (
        ('text', '文字'), ('sticker', '贴纸'), ('photo', '图片'), ('video', '视频'),
        ('animation', '动画'), ('voice', '语音'), ('audio', '音频'), ('document', '文件'),
        ('video_note', '视频圆点'), ('poll', '投票'), ('contact', '联系人'),
        ('location', '位置'), ('venue', '地点'), ('dice', '骰子'),
        ('checklist', '清单'), ('new_chat_members', '入群服务消息'),
        ('left_chat_member', '离群服务消息'),
    ):
        if getattr(msg, field, None):
            kinds.append(label)
    extra = getattr(msg, 'api_kwargs', None) or {}
    if getattr(msg, 'rich_message', None) or extra.get('rich_message'):
        kinds.append('富文本')
    if extra.get('checklist') and '清单' not in kinds:
        kinds.append('清单')
    if getattr(msg, 'caption', None):
        kinds.append('附说明文字')
    if getattr(msg, 'media_group_id', None):
        kinds.append('媒体组')
    return ' / '.join(kinds) or '其他/未知类型'


def describe(entries):
    lines = []
    for code, stage, error in entries:
        detail = (f'，说明={DETAIL_LABELS[error]}' if error in DETAIL_LABELS else
                  f'，异常={error}' if error else '')
        lines.append(f'{LABELS.get(code, code)}（阶段={stage}{detail}）')
    return '\n'.join(lines) or '旧路径未提供细分原因，需检查日志'


def profile_insufficient_only(entries):
    """A known short input is neither a clean verdict nor a model/read failure."""
    return bool(entries) and all(code == 'profile_insufficient' for code, _, _ in entries)


def profile_metadata(routing):
    """Only bounded counts, booleans and fixed states; never copy source strings."""
    if not isinstance(routing, dict):
        return {}
    safe = {}
    for key in ('nickname_clean_length', 'bio_clean_length'):
        value = routing.get(key)
        if key in routing and (value is None or type(value) is int and 0 <= value <= 1000000):
            safe[key] = value
    for key in ('nickname_checked', 'bio_checked', 'profile_submitted'):
        if type(routing.get(key)) is bool:
            safe[key] = routing[key]
    for key, states in (
        ('profile_read_state', ('read', 'cached', 'failed', 'not_read')),
        ('bio_cache_state', ('hit', 'miss', 'stale', 'bypassed')),
        ('profile_cache_state', ('hit', 'miss', 'stale', 'bypassed')),
    ):
        if routing.get(key) in states:
            safe[key] = routing[key]
    return safe


def profile_summary(routing):
    metadata = profile_metadata(routing)
    lines = []
    for key, label in (('nickname_clean_length', '昵称有效长度'), ('bio_clean_length', '简介有效长度')):
        if key in metadata:
            value = metadata[key]
            lines.append(label + '：' + (str(value) if value is not None else '未知（未取得资料）'))
    labels = {
        'profile_read_state': ('简介读取', {'read': '本次读取成功', 'cached': '复用有效缓存',
                                      'failed': '读取失败，不能当作空简介', 'not_read': '尚未读取'}),
        'bio_cache_state': ('简介缓存', {'hit': '命中', 'miss': '未命中', 'stale': '已失效', 'bypassed': '未使用'}),
        'profile_cache_state': ('审核结果缓存', {'hit': '命中（本次未重新送审）', 'miss': '未命中',
                                           'stale': '已失效', 'bypassed': '未使用'}),
    }
    for key, (label, values) in labels.items():
        if key in metadata:
            lines.append(label + '：' + values[metadata[key]])
    if 'profile_submitted' in metadata:
        lines.append('资料送审：' + ('已进入模型请求流程' if metadata['profile_submitted'] else '本次未送审'))
    return '\n'.join(lines)
