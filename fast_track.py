"""Independent fast-track (review-exempt) whitelist with per-user notes.

Only grants review exemption — never admin rights. Stored in fast_track.json as
{user_id: note}. Runtime data is private and never committed.
"""
import json
from pathlib import Path

from env_config import atomic_write

DEFAULT_NOTE = "发言五条以上"
MAX_ENTRIES = 5000


def _path(root):
    return Path(root) / 'fast_track.json'


def load(root):
    path = _path(root)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text('utf-8'))
    except (ValueError, OSError):
        return {}
    if not isinstance(data, dict):
        # 兼容旧的纯 ID 列表格式
        if isinstance(data, list):
            return {str(x): DEFAULT_NOTE for x in data}
        return {}
    result = {}
    for uid, note in data.items():
        uid = str(uid).strip()
        if uid.isdigit():
            result[uid] = str(note)[:80] if note else DEFAULT_NOTE
    return result


def save(root, entries):
    atomic_write(_path(root), json.dumps(entries, ensure_ascii=False, indent=2))


def add(root, user_id, note=DEFAULT_NOTE):
    entries = load(root)
    uid = str(user_id)
    if uid in entries:
        return False
    if len(entries) >= MAX_ENTRIES:
        return False
    entries[uid] = str(note)[:80] or DEFAULT_NOTE
    save(root, entries)
    return True


def remove(root, user_id):
    entries = load(root)
    if str(user_id) not in entries:
        return False
    entries.pop(str(user_id))
    save(root, entries)
    return True


def is_member(entries, user_id):
    return str(user_id) in entries
