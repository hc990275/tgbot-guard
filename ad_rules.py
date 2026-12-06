"""Editable risk signals. These hints retain AI review and never become ban phrases."""
import json
import re
from pathlib import Path

import regex


def safe_search(pattern, text, flags=0):
    try:
        return bool(regex.search(pattern, text[:12000], flags=flags, timeout=0.01))
    except (TimeoutError, regex.error):
        return False


DEFAULT_RULES = {'text': [], 'compact': [], 'buttons': []}


def validate_rules(data):
    if not isinstance(data, dict) or set(data) != {'text', 'compact', 'buttons'}:
        raise ValueError('规则必须包含正文、压缩文本和按钮词三个列表')
    result = {}
    for key in ('text', 'compact'):
        rows = data[key]
        if not isinstance(rows, list) or len(rows) > 150:
            raise ValueError('每类最多 150 条规则')
        result[key] = []
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) != 2:
                raise ValueError('规则格式：说明|正则表达式')
            pattern, label = row
            if not isinstance(pattern, str) or not isinstance(label, str) or not pattern or not label or len(pattern) > 600 or len(label) > 100:
                raise ValueError('正则表达式或说明无效')
            try:
                re.compile(pattern)
            except re.error:
                raise ValueError('正则表达式语法错误') from None
            result[key].append([pattern, label])
    buttons = data['buttons']
    if not isinstance(buttons, list) or len(buttons) > 200 or any(not isinstance(v, str) or not v.strip() or len(v) > 80 for v in buttons):
        raise ValueError('按钮词无效：每行一词，最多 200 条')
    result['buttons'] = list(dict.fromkeys(v.strip() for v in buttons))
    return result


def load_rules(root):
    path = Path(root) / 'ad_rules.json'
    return validate_rules(json.loads(path.read_text('utf-8')) if path.exists() else DEFAULT_RULES)


def parse_rule_lines(raw):
    rows = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        label, separator, pattern = line.partition('|')
        if not separator:
            raise ValueError('规则格式：说明|正则表达式')
        rows.append([pattern.strip(), label.strip()])
    return rows


def format_rule_lines(rows):
    return '\n'.join(label + '|' + pattern for pattern, label in rows)


POLICY_FIELDS = ('discussion', 'tool', 'crime', 'recruit', 'reward', 'profile_trigger', 'text_prompt', 'profile_prompt', 'router_prompt')


def validate_policy(data):
    if not isinstance(data, dict) or set(data) != set(POLICY_FIELDS) | {'bot_checks'}:
        raise ValueError('审核策略字段不完整')
    result = {'bot_checks': data['bot_checks']}
    if type(result['bot_checks']) is not bool:
        raise ValueError('机器人结构检查开关无效')
    for key in POLICY_FIELDS:
        value = data[key]
        if not isinstance(value, str) or len(value) > 16000:
            raise ValueError('审核策略文本无效')
        if key not in ('text_prompt', 'profile_prompt') and value:
            try:
                re.compile(value)
            except re.error:
                raise ValueError('策略正则表达式无效') from None
        result[key] = value
    return result


def load_policy(root):
    path = Path(root) / 'ad_policy.json'
    return validate_policy(json.loads(path.read_text('utf-8'))) if path.exists() else {**dict.fromkeys(POLICY_FIELDS, ''), 'bot_checks': False}
