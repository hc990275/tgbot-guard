"""Emoji-status (custom emoji) ID based defense.

Telegram stores a user's emoji status as a custom emoji ID. PTB 22.8 doesn't
expose it on Chat, so we read the raw getChat response. Abnormal ad accounts
reuse the same "看我简介" style emoji status; tracking its ID gives a precise,
zero-cost signal that doesn't depend on full_name text or vision models.

Runtime data: emoji_status.json (private, never committed).
"""
import json
from pathlib import Path

from env_config import atomic_write


DEFAULT_BLOCKED = [
    # “看我简介” 彩色竖排自定义表情，引流号通用状态（从违规账号采集）
    {"id": "5109774088709079680", "note": "看我简介引流表情"},
]


def _path(root):
    return Path(root) / 'emoji_status.json'


def load(root):
    path = _path(root)
    if not path.exists():
        return {"blocked": list(DEFAULT_BLOCKED)}
    try:
        data = json.loads(path.read_text('utf-8'))
    except (ValueError, OSError):
        return {"blocked": list(DEFAULT_BLOCKED)}
    if isinstance(data, dict) and isinstance(data.get("blocked"), list):
        blocked = []
        for item in data["blocked"]:
            if isinstance(item, dict) and str(item.get("id", "")).strip():
                blocked.append({"id": str(item["id"]).strip(), "note": str(item.get("note", ""))[:80]})
            elif isinstance(item, str) and item.strip():
                blocked.append({"id": item.strip(), "note": ""})
        return {"blocked": blocked}
    return {"blocked": list(DEFAULT_BLOCKED)}


def save(root, data):
    atomic_write(_path(root), json.dumps(data, ensure_ascii=False, indent=2))


def is_blocked(data, emoji_id):
    if not emoji_id:
        return None
    eid = str(emoji_id).strip()
    for item in data.get("blocked", []):
        if item["id"] == eid:
            return item.get("note") or "命中违规表情状态黑名单"
    return None


def add(root, emoji_id, note=""):
    data = load(root)
    eid = str(emoji_id).strip()
    if not eid or any(i["id"] == eid for i in data["blocked"]):
        return False
    data["blocked"].append({"id": eid, "note": str(note)[:80]})
    save(root, data)
    return True


def remove(root, emoji_id):
    data = load(root)
    eid = str(emoji_id).strip()
    before = len(data["blocked"])
    data["blocked"] = [i for i in data["blocked"] if i["id"] != eid]
    if len(data["blocked"]) == before:
        return False
    save(root, data)
    return True
