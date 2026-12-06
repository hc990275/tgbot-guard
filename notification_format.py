"""Telegram HTML fragments. Values are bounded before escaping; tags stay intact."""
import html
import json
import re
from html.parser import HTMLParser


def fit_message(value, limit=3900):
    """Limit visible UTF-16 units without cutting tags, entities or emoji pairs."""
    class Limiter(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts, self.stack, self.used = [], [], 0
            self.stopped = False

        def handle_starttag(self, tag, attrs):
            if self.stopped:
                return
            attributes = ''.join(' ' + key + ('' if val is None else
                                 '="' + html.escape(val, quote=True) + '"')
                                 for key, val in attrs)
            self.parts.append('<' + tag + attributes + '>')
            self.stack.append(tag)

        def handle_endtag(self, tag):
            if not self.stopped and self.stack and self.stack[-1] == tag:
                self.parts.append('</' + self.stack.pop() + '>')

        def handle_data(self, data):
            if self.stopped:
                return
            kept = []
            for char in data:
                units = 2 if ord(char) > 0xffff else 1
                if self.used + units > limit - 1:
                    self.stopped = True
                    kept.append('…')
                    break
                kept.append(char)
                self.used += units
            self.parts.append(html.escape(''.join(kept)))

    parser = Limiter()
    parser.feed(value)
    parser.close()
    return ''.join(parser.parts) + ''.join('</' + tag + '>' for tag in reversed(parser.stack))


def quote(text, *, expandable=False, limit=700):
    text = str(text or '').strip()
    if not text:
        return ''
    if len(text) > limit:
        text = text[:limit] + '…'
    attr = ' expandable' if expandable else ''
    return f'<blockquote{attr}>{html.escape(text)}</blockquote>'


def visible_units(value):
    """Count rendered UTF-16 units, excluding markup and decoding entities."""
    class Counter(HTMLParser):
        used = 0

        def handle_data(self, data):
            self.used += len(data.encode('utf-16-le')) // 2

    parser = Counter(convert_charrefs=True)
    parser.feed(value)
    parser.close()
    return parser.used


def receipt(receipts, *, limit=600):
    """Display only a model's explicit ad flag and reason, never its raw JSON."""
    labels = {'text_and_route': '正文', 'text': '正文', 'profile': '资料',
              'profile_context': '联合检查', 'manual_check': '手动检查', 'review': '审核'}
    blocks = []
    for stage, value in (receipts or {}).items():
        if isinstance(value, str):
            try:
                raw = value.strip()
                if raw.startswith('```'):
                    raw = raw.split('\n', 1)[-1].rsplit('```', 1)[0]
                value = json.loads(raw)
            except (ValueError, TypeError):
                value = {}
        if not isinstance(value, dict):
            value = {}
        flag = value.get('is_ad')
        if flag is True and value.get('rejected'):
            verdict = '是（未采纳）'
        else:
            verdict = '是' if flag is True else '否' if flag is False else '未返回'
        reason = value.get('reason')
        reason = reason.strip() if isinstance(reason, str) and reason.strip() else '未返回可读原因'
        blocks.append(f"{labels.get(stage, '审核')}\n广告：{verdict}\n原因：{reason[:220]}")
    if not blocks:
        return ''
    return '🧾 <b>AI回执（原始判定）</b>\n' + quote('\n\n'.join(blocks), expandable=True, limit=limit) + '\n'


def check_result(result):
    from review_verdict import source_labels
    verdict = ('广告违规' if result.get('is_ad') and result.get('checked') else
               '广告违规' if result.get('profile_ad') else
               '需人工复核' if result.get('needs_review') else
               '未发现广告' if result.get('checked') else '检查未完成')
    lines = [f'结论：{verdict}',
              '正文：' + str(result.get('text_result') or result.get('source') or '未检查'),
              '昵称：' + str(result.get('name_result') or '未单独记录'),
              '简介：' + str(result.get('bio_result') or '未单独记录'),
              '简介读取：' + str(result.get('bio_status') or '未获取')]
    if result.get('violation_sources'):
        lines.insert(1, '违规来源：' + source_labels(result['violation_sources']))
    elif result.get('profile_ad'):
        lines.insert(1, '违规来源：资料（旧记录未区分昵称/简介）')
    if result.get('needs_review') and result.get('is_ad'):
        lines.append('补充状态：另有字段检查未完成或证据不符，不覆盖已核实违规')
    if not result.get('checked') and result.get('source'):
        lines.append('状态：' + str(result['source']))
    if result.get('scope_note'):
        lines.append('范围：' + str(result['scope_note']))
    if result.get('reasons'):
        lines.append('原因：' + '；'.join(result['reasons'])[:350])
    card = '<b>检查结果</b>\n' + quote('\n'.join(lines), limit=650) + '\n'
    report = result.get('review_report') or {}
    if report.get('attempts'):
        lines = [f"模型提交：{report['attempts']}/3 次"]
        for label, excerpt in report.get('issues', []):
            lines.append(label + ('：' + excerpt if excerpt else ''))
        card += quote('\n'.join(lines), limit=450) + '\n'
    if 'nickname_checked' in result:
        card += review_status({**result, 'profile_read_state': 'failed' if result.get('bio_status') == '读取失败' else 'read'})
    receipts_html = receipt(result.get('ai_receipts'))
    if receipts_html and verdict != '广告违规' and '广告：是' in receipts_html:
        # 模型原始意见未被字段证据校验采纳时，避免卡片出现「结论未违规、回执却写广告：是」的矛盾。
        note = result.get('receipt_note') or '对应字段证据未通过校验，未采纳、未处罚'
        receipts_html += quote('说明：以上为模型原始意见；' + note + '。', limit=160)
    card += receipts_html
    snapshot = result.get('evidence') or ''
    if result.get('profile_evidence'):
        snapshot += '\n资料证据：' + result['profile_evidence']
    if snapshot:
        card += '<b>内容快照</b>\n' + quote(snapshot, expandable=True, limit=600) + '\n'
    return card


def audit_operation(action_type, reason=''):
    """Separate the triggering entry from the requested action, not its success."""
    entry = next((name for marker, name in (
        ('/spam', '/spam'), ('/ban', '/ban'), ('/emoji', '/emoji'),
        ('/unban', '/unban'), ('自助复核', '自助解封'),
        ('后台', '后台操作'), ('管理卡片', '管理卡片'),
        ('复审核实', '人工复审'), ('一键', '管理按钮')) if marker in reason), '')
    if action_type == '全网黑名单 · 加黑':
        return f'{entry or "加黑"} · 永久封禁'
    if action_type == '全网信任白名单 · 加白':
        return f'{entry or "加白"} · 解封并永久加白'
    if action_type in ('已解封', '部分解封', '解封未确认'):
        if '移黑' in reason or '不加白' in reason:
            return f'{entry or "移黑"} · 移出黑名单（未加白）'
        return f'{entry or "解封"} · 解除限制并永久加白'
    aliases = {
        '/spam 违规处置': '/spam · 永久封禁',
        '管理员指令解除封禁': '/unban · 解封并永久加白',
        '群内管理员快捷解封放行': '快捷解封 · 解封并永久加白',
    }
    return aliases.get(action_type, action_type if ' · ' in action_type else f'{action_type} · 记录')


def matched_rule(reason, receipts=None):
    """Name only evidenced sources; a router call alone is not a violation source."""
    reason = str(reason or '').strip()
    reason = reason.replace('命中关键词「', '命中广告关键词库「')
    if '表情' in reason:
        reason = re.sub(r'\(([0-9]{1,30})\)', r'（表情 ID：\1）', reason)
    if '加入全网黑名单' in reason and ('管理员' in reason or '指令' in reason):
        return '人工加黑（未触发自动规则）：' + reason
    labels = {'text_and_route': '正文/昵称联合', 'text': '正文', 'profile': '昵称/简介',
              'profile_context': '联合检查', 'manual_check': '手动检查', 'review': '复审'}
    sources = [labels.get(stage, '审核') for stage, value in (receipts or {}).items()
               if isinstance(value, dict) and value.get('is_ad') is True]
    if any(marker in reason for marker in ('词库', '黑名单', '表情', '规则', '群规')):
        return reason
    if sources or 'AI' in reason:
        return 'AI 审核' + ('（' + '、'.join(sources) + '）' if sources else '') + '：' + reason
    if any(marker in reason for marker in ('管理员', '人工', '管理卡片', '加黑', '加白', '解封放行')):
        return '人工操作（未触发自动规则）：' + reason
    if '超时' in reason or '逾期' in reason:
        return '复核超时规则：' + reason
    return reason or '未单独记录规则来源'


def action_result(result, *, chat_link=None, limit=2600):
    """Render a compact receipt; counts and per-group outcomes stay expandable."""
    from action_result import ActionResult, action_summary, exclusion_reason
    if not isinstance(result, ActionResult):
        return ['<b>处置结果</b>\n' + quote(action_summary(result), expandable=True)]

    data = result.as_dict()
    label = '封禁' if result.action == 'ban' else '解封'
    # 只保留“当前状态”一列：已封禁/未封禁本身就是结论，API 是否接受属于中间账目。
    overview = f"{label}目标群组：{data['total']} 个\n群名 ｜ 当前状态"
    rows = []
    current_states = ({'banned': '已封禁', 'not_permanently_banned': '非永久封禁',
                       'not_banned': '未封禁', 'not_member': '不在群', 'unknown': '未确认',
                       'skipped': '跳过'}
                      if result.action == 'ban' else
                      {'not_banned': '未封禁', 'still_banned': '仍封禁',
                       'not_member': '不在群（未加入或已退出）', 'unknown': '未确认', 'skipped': '跳过'})
    for row in result.rows:
        raw_title = ' '.join(str(row.get('title') or '群名未获取').split())[:100] or '群名未获取'
        if raw_title.lstrip('-').isdigit():
            raw_title = '群名未获取'
        title = html.escape(raw_title)
        url = chat_link(row['chat_id']) if chat_link else ''
        if (isinstance(url, str) and len(url) <= 2048
                and url.startswith(('https://t.me/', 'https://telegram.me/',
                                    'tg://openmessage?'))):
            title = f'<a href="{html.escape(url, quote=True)}">{title}</a>'
        status = ''
        if row['status'] == 'skipped':
            excluded = exclusion_reason(row)
            status = f'跳过（{excluded}）' if excluded else '未确认（未记录排除原因）'
        current = current_states.get(row.get('current_state'), '未确认')
        shown = status or current
        rendered = f'{title}：{html.escape(shown)}'
        units = len(f'{raw_title}：{shown}\n'.encode('utf-16-le')) // 2
        rows.append((rendered, units))
    if not rows:
        rows.append(('没有可执行的目标群', 11))

    heading = html.escape(overview)
    heading_units = len((overview + '\n').encode('utf-16-le')) // 2
    chunks, current, used = [], [heading], heading_units
    for line, units in rows:
        if len(current) > 1 and used + units > limit:
            chunks.append('\n'.join(current))
            current, used = [heading], heading_units
        current.append(line)
        used += units
    chunks.append('\n'.join(current))
    return [f'<b>{label}结果</b>\n<blockquote expandable>{chunk}</blockquote>'
            for chunk in chunks]


def action_result_embedded(result, *, chat_link=None):
    """Whether the complete expandable receipt fits safely in one audit card."""
    from action_result import ActionResult
    return isinstance(result, ActionResult) and len(action_result(result, chat_link=chat_link, limit=1200)) == 1


def review_status(routing):
    """Only factual submission/read states, never infer submission from an ad verdict."""
    if not isinstance(routing, dict):
        return ''
    name = '昵称已送检' if routing.get('nickname_checked') is True else '昵称未送检'
    if routing.get('profile_read_state') == 'failed':
        bio = '简介读取失败'
    elif routing.get('bio_checked') is True:
        bio = '简介已送检'
    else:
        bio = '简介未送检'
    # This old state is retained only to explain historical traces, not current decisions.
    note = '\n历史记录：资料独立违规曾仅转人工复核。' if routing.get('profile_state') == 'profile_ad_review' else ''
    sources = [key for key in ('text', 'name', 'bio', 'combined') if routing.get(key + '_violation') is True]
    if sources:
        from review_verdict import source_labels
        note += '\n已核实违规来源：' + source_labels(sources)
    return quote('检查范围：' + name + ' / ' + bio + note, limit=220) + '\n'


def profile_diagnostics(routing):
    from review_diagnostics import profile_summary
    summary = profile_summary(routing)
    return quote(summary, limit=450) + '\n' if summary else ''
