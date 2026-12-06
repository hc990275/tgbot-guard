"""Parse the machine-readable ``#分析`` records posted in the audit group.

The record is a JSON object produced by another bot from an external group.
Parsing is deliberately strict: only ``manual_submit`` records with a real
``user_id`` are accepted, so a pasted/ad-hoc JSON cannot be used to ban an
arbitrary account.  Validation and field attribution live here (pure
functions); the Telegram handler and model call stay in ``app.py``.
"""
import json

import kw_candidates

PREFIX = "#分析"
MANUAL_SOURCE = "manual_submit"
EXPECTED_ACCOUNT = "s5_tgbot_guard"
TEXT_LIMIT = 1500
NAME_LIMIT = 500
BIO_LIMIT = 1500
MAX_BUTTONS = 20
MAX_ENTITIES = 50

# Telethon class names and already-normalized Bot API names are both accepted;
# formatting-only entities are dropped because they carry no ad evidence.
_ENTITY_TYPES = {
    "mention": "mention",
    "MessageEntityMention": "mention",
    "url": "url",
    "MessageEntityUrl": "url",
    "text_link": "text_link",
    "MessageEntityTextUrl": "text_link",
    "email": "email",
    "MessageEntityEmail": "email",
    "phone_number": "phone_number",
    "MessageEntityPhone": "phone_number",
    "text_mention": "text_mention",
    "MessageEntityTextMention": "text_mention",
    "MessageEntityMentionName": "text_mention",
}

_BIO_STATES = {
    "ok": "ok", "已读取": "ok", "读取成功": "ok", "read": "ok",
    "empty": "empty", "空简介": "empty", "none": "empty", "空": "empty",
    "failed": "failed", "读取失败": "failed", "失败": "failed", "error": "failed",
}


def _as_int(value):
    if isinstance(value, bool):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _utf16_slice(text, offset, length):
    offset, length = _as_int(offset), _as_int(length)
    if offset < 0 or length <= 0:
        return ""
    raw = (text or "").encode("utf-16-le")
    start, end = offset * 2, (offset + length) * 2
    if start >= len(raw):
        return ""
    return raw[start:end].decode("utf-16-le", errors="replace")


def normalize_bio_status(value, bio=""):
    state = _BIO_STATES.get(str(value or "").strip().lower())
    if state:
        return state
    return "ok" if str(bio or "").strip() else "empty"


def normalize_entities(raw, text=""):
    """Return actionable entities only, each with visible ``text`` (no offsets)."""
    result, seen = [], set()
    for item in raw if isinstance(raw, (list, tuple)) else ():
        if not isinstance(item, dict):
            continue
        kind = _ENTITY_TYPES.get(str(item.get("type") or "").strip())
        if not kind:
            continue
        value = item.get("text")
        if not isinstance(value, str) or not value:
            value = _utf16_slice(text, item.get("offset"), item.get("length"))
        value = str(value or "").strip()
        if not value:
            continue
        entry = {"type": kind, "text": value}
        if kind == "text_link":
            url = item.get("url")
            if not isinstance(url, str) or not url.strip():
                continue
            entry["url"] = url.strip()[:2048]
        elif kind == "text_mention":
            target = item.get("user") if isinstance(item.get("user"), dict) else {}
            uid = _as_int(item.get("user_id") or target.get("id"))
            if uid <= 0:
                continue
            entry["user_id"] = uid
        signature = (kind, value, entry.get("url", ""), entry.get("user_id", 0))
        if signature in seen:
            continue
        seen.add(signature)
        result.append(entry)
        if len(result) >= MAX_ENTITIES:
            break
    return result


def _buttons(data):
    texts, urls, seen = [], [], set()
    for item in data.get("buttons_info") if isinstance(data.get("buttons_info"), list) else ():
        if not isinstance(item, dict):
            continue
        text = str(item.get("text") or "").strip()
        if text and text not in seen:
            seen.add(text)
            texts.append(text[:200])
        url = item.get("url")
        if isinstance(url, str) and url.strip() and url.strip() not in urls:
            urls.append(url.strip()[:2048])
    for item in data.get("buttons") if isinstance(data.get("buttons"), list) else ():
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            texts.append(text[:200])
    return texts[:MAX_BUTTONS], urls[:MAX_BUTTONS]


def parse(message_text):
    """Parse a ``#分析`` message; return a normalized record or ``None``."""
    text = str(message_text or "").strip()
    if not text.startswith(PREFIX):
        return None
    body = text[len(PREFIX):].strip()
    start = body.find("{")
    if start < 0:
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(body[start:])
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if str(data.get("record") or data.get("source") or "").strip() != MANUAL_SOURCE:
        return None
    uid = _as_int(data.get("user_id"))
    if uid <= 0 or _as_int(data.get("message_id")) <= 0:
        return None

    raw_text = data.get("text")
    if not isinstance(raw_text, str):
        raw_text = data.get("caption") if isinstance(data.get("caption"), str) else ""
    raw_text = raw_text.strip()
    truncated = data.get("text_truncated") is True or len(raw_text) > TEXT_LIMIT
    bio = data.get("bio")
    bio = bio[:BIO_LIMIT] if isinstance(bio, str) else ""
    buttons, button_urls = _buttons(data)
    media_type = str(data.get("media_type") or "").strip().lower()[:32]
    rich_blocks = _as_int(data.get("rich_blocks"))
    if rich_blocks > 0 or media_type == "rich":
        media_type = "rich"
    elif not media_type:
        media_type = "text" if raw_text else "unsupported"
    elif media_type == "none":
        media_type = "unsupported" if not raw_text and not buttons else "text"

    return {
        "account": str(data.get("account") or "")[:64],
        "chat_id": _as_int(data.get("chat_id")),
        "message_id": _as_int(data.get("message_id")),
        "user_id": uid,
        "full_name": str(data.get("full_name") or "").strip()[:NAME_LIMIT],
        "username": str(data.get("username") or "").strip().lstrip("@")[:64],
        "bio": bio,
        "bio_status": normalize_bio_status(data.get("bio_status"), bio),
        "text": raw_text[:TEXT_LIMIT],
        "text_truncated": bool(truncated),
        "entities": normalize_entities(data.get("entities"), raw_text),
        "buttons": buttons,
        "button_urls": button_urls,
        "media_type": media_type,
        "rich_blocks": rich_blocks,
        "source": MANUAL_SOURCE,
    }


def record_key(record):
    return f"{record.get('chat_id', 0)}:{record.get('message_id', 0)}"


def text_source(record):
    """Everything the model may quote as current-message evidence."""
    parts = [str(record.get("text") or "")]
    entity_lines = []
    for entity in record.get("entities") or ():
        kind, value = entity.get("type"), entity.get("text", "")
        if kind == "text_link":
            entity_lines.append(f"{value} -> {entity.get('url', '')}")
        elif kind == "text_mention":
            entity_lines.append(f"{value} (tg://user?id={entity.get('user_id', '')})")
        else:
            entity_lines.append(value)
    if entity_lines:
        parts.append("[当前消息实体] " + " | ".join(entity_lines))
    button_lines = []
    for index, value in enumerate(record.get("buttons") or ()):
        urls = record.get("button_urls") or []
        target = urls[index] if index < len(urls) else ""
        button_lines.append(f"{value} -> {target}" if target else value)
    if button_lines:
        parts.append("[当前消息按钮] " + " | ".join(button_lines))
    return "\n".join(part for part in parts if part)


def field_source(record, kind):
    if kind == "name":
        return str(record.get("full_name") or "")
    if kind == "bio":
        return "" if record.get("bio_status") == "failed" else str(record.get("bio") or "")
    return text_source(record)


def merge_verdicts(record, ai_data, validate, local_hits=None):
    """Merge local library hits with independent per-field model verdicts.

    ``validate(evidence, source)`` must reject evidence absent from the field.
    A model flag with no usable quote is reported as an invalid field instead
    of being counted as a violation, so one field can never borrow another's
    evidence.  A failed bio read is never judged.
    """
    local_hits = local_hits or {}
    ai_ok = isinstance(ai_data, dict)
    fields, invalid = {}, []

    for kind in ("name", "bio", "text"):
        field = {"ad": False, "checked": False, "source": "",
                 "evidence": "", "keyword": "", "note": ""}
        hit = str(local_hits.get(kind) or "").strip()
        if hit:
            field.update(ad=True, checked=True, source="local", evidence=hit)

        if kind == "bio" and str(record.get("bio_status") or "") == "failed":
            field["note"] = "简介读取失败"
            if ai_ok and ai_data.get("bio_is_ad") is True:
                invalid.append("bio")
            fields[kind] = field
            continue

        if not ai_ok:
            field["note"] = field["note"] or "AI 未完成"
            fields[kind] = field
            continue

        flag_key = "text_is_ad" if kind == "text" else kind + "_is_ad"
        evidence_key = "text_evidence" if kind == "text" else kind + "_evidence"
        keyword_key = "text_keyword" if kind == "text" else kind + "_keyword"
        flag = ai_data.get(flag_key)
        if flag is None and kind == "text":
            flag = ai_data.get("message_is_ad")
            evidence_key, keyword_key = "message_evidence", "ad_keyword"
        if type(flag) is not bool:
            field["note"] = "AI 未返回该字段结论"
            fields[kind] = field
            continue

        field["checked"] = True
        evidence = ai_data.get(evidence_key)
        keyword = ai_data.get(keyword_key)
        if flag:
            usable = validate(evidence, field_source(record, kind))
            # 昵称/简介只有联系方式（链接、@用户名、机器人指路）时不算广告证据。
            if usable and kind in ("name", "bio") and kw_candidates.contact_only(evidence):
                usable = False
            if usable:
                field.update(ad=True, evidence=str(evidence).strip()[:300],
                             keyword=str(keyword or "").strip()[:64])
                field["source"] = "both" if hit else "ai"
            else:
                field["note"] = "证据不符，未按该字段处罚"
                invalid.append(kind)
        fields[kind] = field

    return {"fields": fields, "invalid": invalid, "ai_ok": ai_ok}


def violations(merged):
    return [kind for kind, field in merged["fields"].items() if field.get("ad")]


def is_actionable(record):
    return bool(str(record.get("text") or "").strip() or record.get("buttons")
                or str(record.get("full_name") or "").strip()
                or (record.get("bio_status") != "failed" and str(record.get("bio") or "").strip()))

_AI_ALIASES = {
    "is_ad": "text_is_ad", "ad": "text_is_ad", "广告": "text_is_ad",
    "ad_is_ad": "text_is_ad", "message_is_ad": "text_is_ad",
    "nickname_is_ad": "name_is_ad", "name_ad": "name_is_ad",
    "签名": "bio_is_ad", "signature_is_ad": "bio_is_ad", "profile_is_ad": "bio_is_ad",
    "ad_keyword": "text_keyword", "message_keyword": "text_keyword",
    "message_evidence": "text_evidence", "ad_evidence": "text_evidence",
    "原因": "reason", "理由": "reason",
}

_NESTED_FIELDS = {"name": "name", "昵称": "name", "bio": "bio", "简介": "bio",
                  "text": "text", "正文": "text", "message": "text"}


def normalize_ai_verdict(data):
    """Fold common off-schema model answers into the three-field verdict shape.

    Weaker models sometimes answer ``{"is_ad": true, "reason": "…"}`` or use a
    nested per-field object instead of the requested flat keys.  Only aliases are
    remapped here; unknown keys are kept, so ``merge_verdicts`` still decides
    which fields actually carry a usable boolean and quote.
    """
    if not isinstance(data, dict):
        return {}
    result = dict(data)
    for key, target in _AI_ALIASES.items():
        if key in data and target not in result:
            result[target] = data[key]
    nested = data.get("fields") if isinstance(data.get("fields"), dict) else {}
    for key, value in nested.items():
        kind = _NESTED_FIELDS.get(str(key).strip().lower())
        if not kind or not isinstance(value, dict):
            continue
        for source, target in (("is_ad", kind + "_is_ad"), ("evidence", kind + "_evidence"),
                               ("keyword", kind + "_keyword"), ("广告", kind + "_is_ad")):
            if source in value and target not in result:
                result[target] = value[source]
    return result


def ai_response_ok(data):
    """A usable model answer must classify at least one of the three fields."""
    if not isinstance(data, dict):
        return False
    return any(type(data.get(kind + "_is_ad")) is bool for kind in ("name", "bio", "text"))
