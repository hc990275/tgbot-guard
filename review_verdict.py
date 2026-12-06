"""Field attribution without joining sources or trusting model explanations."""
import re

_LINK = re.compile(r'(?:https?://|t\.me/|www\.)\S*', re.I)


def _contact_only_evidence(evidence):
    """简介只写联系方式（链接 / @用户名 / 机器人指路）时，不构成广告证据。

    「本人频道 t.me/…」「请务必通过专属机器人留言 t.me/…」这类写法在 Telegram
    属正常用法；判定由去掉联系方式后剩余的实质内容决定。
    """
    try:
        import kw_candidates
    except Exception:
        return False
    return kw_candidates.contact_only(evidence)


def profile_findings(data, name, bio, validate):
    findings, invalid = {}, []
    def acceptable(evidence, source):
        return validate(evidence, source) and not _contact_only_evidence(evidence)

    if any(key in data for key in ('name_is_ad', 'bio_is_ad')):
        for kind, source in (('name', name), ('bio', bio)):
            flag = data.get(kind + '_is_ad')
            if type(flag) is not bool:
                invalid.append(kind)
            elif flag:
                evidence = data.get(kind + '_evidence')
                if acceptable(evidence, source):
                    findings[kind] = evidence
                else:
                    invalid.append(kind)
    else:
        evidence = data.get('profile_evidence', data.get('evidence'))
        for kind, source in (('name', name), ('bio', bio)):
            if acceptable(evidence, source):
                findings[kind] = evidence
        if len(findings) > 1:
            # A legacy undifferentiated quote cannot prove both fields independently.
            findings.clear()
            invalid.append('ambiguous_profile_source')
        elif not findings:
            invalid.append('profile')
    if not findings and data.get('profile_is_ad') is True:
        if not invalid:
            invalid.append('profile')
    return findings, invalid


def source_labels(sources):
    labels = {'text': '正文', 'name': '昵称', 'bio': '简介', 'combined': '消息与资料联合招揽'}
    return '、'.join(labels[key] for key in dict.fromkeys(sources) if key in labels) or '未确定'


def manual_feedback(data, sources, name, bio, validate):
    """Fixed feedback labels; unsuccessful model quotations are display data only."""
    if not isinstance(data, dict):
        return [('未返回 JSON 对象', '')], False
    issues = []
    flags = ('message_is_ad', 'profile_is_ad', 'combined_is_ad')
    if (any(type(data.get(k)) is not bool for k in ('is_ad', *flags))
            or not isinstance(data.get('reason'), str)):
        issues.append(('结论字段缺失或类型错误', ''))
    status = data.get('status', 'classified')  # compatible with older provider replies
    if status != 'classified':
        return [('模型未能定性' if status == 'unknown' else '状态字段无效', '')], False
    if data.get('is_ad') != any(data.get(k) is True for k in flags):
        issues.append(('总结论与分项不一致', ''))
    def check(label, key, texts, minimum):
        q = data.get(key)
        if any(validate(q, text, min_chars=minimum) for text in texts):
            return True
        issues.append((label, q[:100] if isinstance(q, str) else ''))
        return False
    verified = False
    if data.get('message_is_ad') is True:
        verified = check('正文或按钮引文未匹配', 'message_evidence', sources, 4)
    if data.get('combined_is_ad') is True:
        current = check('联合判断的正文引文未匹配', 'current_evidence', sources, 2)
        profile = check('联合判断的资料引文未匹配', 'context_evidence', (name,bio), 4)
        verified |= current and profile
    if data.get('profile_is_ad') is True or any(k in data for k in ('name_is_ad','bio_is_ad')):
        findings, invalid = profile_findings(data, name, bio, validate)
        verified |= bool(findings)
        for k in invalid:
            if k in ('name','bio') and k+'_is_ad' not in data:
                continue
            q = data.get(k+'_evidence')
            issues.append(({'name':'昵称引文无效','bio':'简介引文无效'}.get(k,'资料引文归属无效'), q[:100] if isinstance(q,str) else ''))
    return issues, verified
