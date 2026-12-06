"""资料特征词清洗工具 (kw_candidates.py)

历史遗留文件名。原「AI 候选词池 + 管理员确认」流程已下线：昵称/简介特征词
由 AI 判定违规后直接写入正式词库 name_keywords.json / bio_keywords.json。
本模块现在只提供字段映射与关键词清洗，供 app.py 自动入库使用。
"""
import re

POOL_FIELD = {"name": "name_keywords", "bio": "bio_keywords"}

# 「频道 / 交流群 / 群组 / 联系方式」这类词正常人也会写，单独学成特征词会误封。
# 判定：去掉这些通用词后没有剩下实质内容（<2 字）就视为泛化词，不入库、也不参与命中。
GENERIC_TERMS = (
    "交流频道", "交流群", "频道", "群组", "群聊", "群号", "群", "私聊", "私信",
    "订阅", "关注", "点击", "加入", "欢迎", "官方", "客服", "联系", "主页",
    "简介", "资料", "链接", "网址", "复制", "打开", "更多", "内容", "分享",
    "资源", "群主", "管理员", "公告", "通知", "社区", "讨论", "会员", "粉丝",
    "本人", "我的", "你的", "大家", "专属", "机器人", "留言",
    "telegram", "tme", "https", "http", "www", "com", "cn", "tg",
)

# 联系方式措辞：链接、@用户名、机器人/客服指路本身不是广告内容。
# 和 GENERIC_TERMS 一起用于「只剩联系方式」判定；不单独当特征词命中。
CONTACT_TERMS = (
    "请务必", "务必", "请", "通过", "添加", "加我", "好友", "咨询", "即可",
    "获取", "了解", "详情", "唯一", "指定", "bot",
)
_SEMANTIC = re.compile(r'[\u4e00-\u9fffA-Za-z0-9]')
_LINKLIKE = re.compile(r'(?:https?://|t\.me/|www\.)', re.I)
_LINK = re.compile(r'(?:https?://|t\.me/|www\.)\S*', re.I)
_HANDLE = re.compile(r'@[A-Za-z0-9_]{3,}', re.I)


def condense(raw) -> str:
    """只保留文字与数字并转小写，便于跨标点/空格比较。"""
    return "".join(_SEMANTIC.findall(str(raw or ""))).lower()


def has_link(raw) -> bool:
    """含外部链接的词条不适合做词库特征（链接是账号级特征）。"""
    return bool(_LINKLIKE.search(str(raw or "")))


def residual(raw) -> str:
    """去掉链接、@用户名、通用词与联系方式措辞后剩下的实质内容。"""
    flat = condense(_HANDLE.sub(' ', _LINK.sub(' ', str(raw or ""))))
    for term in GENERIC_TERMS + CONTACT_TERMS:
        target = condense(term)
        if target:
            flat = flat.replace(target, "")
    return flat


def contact_only(raw) -> bool:
    """整段只剩联系方式（链接 / @用户名 / 机器人指路 / 频道订阅）时为 True。

    这类内容在简介里是正常用法，不能当作广告证据，也不能学成特征词。
    只有确实含联系方式措辞时才判定；普通短词仍由长度规则处理。
    """
    text = str(raw or "").strip()
    if not text:
        return True
    flat = condense(text)
    marked = bool(_LINK.search(text) or _HANDLE.search(text))
    if not marked:
        marked = any(condense(term) and condense(term) in flat
                     for term in GENERIC_TERMS + CONTACT_TERMS)
    if not marked:
        return False
    return len(residual(text)) < 2


def reject_reason(raw) -> str:
    """返回词条不能进正式库的原因；空串表示可以入库。"""
    if has_link(raw):
        return "链接词条"
    if is_generic(raw):
        return "泛化词"
    if contact_only(raw):
        return "联系方式"
    return ""


def is_generic(raw) -> bool:
    """泛化词：整条词只由频道/群组/联系方式等通用词组成，去掉后什么都不剩。"""
    kw = condense(raw)
    if not kw:
        return True
    for term in GENERIC_TERMS:
        kw = kw.replace(condense(term), "")
    return not kw
MAX_KEYWORD_LEN = 24
_BAD_CHARS = re.compile(r'''[|{}[\]"\\'<>;,\n\r\t]''')


def sanitize(raw, max_len: int = MAX_KEYWORD_LEN) -> str:
    """清洗 AI 提取词：压缩空白、剔除分隔符；拒绝过短(<2)/超长/纯符号/空值。"""
    if not isinstance(raw, str):
        return ""
    if _LINKLIKE.search(raw):
        return ""  # 链接是账号级特征，不该变成词库条目
    kw = re.sub(r'\s+', '', raw)
    kw = _BAD_CHARS.sub('', kw).strip()
    if len(kw) < 2 or len(kw) > max_len:
        return ""
    if not re.search(r'[\u4e00-\u9fffA-Za-z0-9]', kw):
        return ""
    if is_generic(kw):
        return ""  # 频道/交流群这类泛化词不入库，避免误封正常简介
    if contact_only(kw):
        return ""  # 「请务必通过专属机器人留言」这类纯联系方式不入库、也不举证
    return kw
