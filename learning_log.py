"""Auto-learning audit trail and promotion gating for formal keyword libraries.

Runtime data lives in learning_log.json (private, never committed). A word only
graduates to a permanent ban library after being independently observed the
configured number of times; the first observation stays in the audit list.
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from env_config import atomic_write

BJ = timezone(timedelta(hours=8))
DEFAULT_PROMOTE_AFTER = 2
MAX_ENTRIES = 500
FIELDS = {
    "phrase": ("ad_library.json", "phrases", "自进化短语库"),
    "ad_keyword": ("ad_keywords.json", "keywords", "广告秒封短语库"),
    "name": ("name_keywords.json", "name_keywords", "昵称词库"),
    "bio": ("bio_keywords.json", "bio_keywords", "简介词库"),
}


def _path(root):
    return Path(root) / "learning_log.json"


def _now():
    return datetime.now(BJ).strftime("%Y-%m-%d %H:%M:%S")


def _load(root):
    path = _path(root)
    if not path.exists():
        return {"entries": [], "promote_after": DEFAULT_PROMOTE_AFTER}
    try:
        data = json.loads(path.read_text("utf-8"))
    except (ValueError, OSError):
        return {"entries": [], "promote_after": DEFAULT_PROMOTE_AFTER}
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        return {"entries": [], "promote_after": DEFAULT_PROMOTE_AFTER}
    try:
        after = int(data.get("promote_after", DEFAULT_PROMOTE_AFTER))
    except (TypeError, ValueError):
        after = DEFAULT_PROMOTE_AFTER
    data["promote_after"] = min(10, max(1, after))
    data["entries"] = [e for e in data["entries"] if isinstance(e, dict)]
    return data


def _save(root, data):
    data["entries"] = data["entries"][-MAX_ENTRIES:]
    atomic_write(_path(root), json.dumps(data, ensure_ascii=False, indent=2))


def get_state(root):
    data = _load(root)
    return {"promote_after": data["promote_after"], "entries": data["entries"][-MAX_ENTRIES:]}


def set_promote_after(root, value):
    data = _load(root)
    data["promote_after"] = min(10, max(1, int(value)))
    _save(root, data)
    return data["promote_after"]


def norm(word):
    return "".join(str(word).split()).lower()


def find_entry(data, kind, word):
    target = norm(word)
    for entry in data["entries"]:
        if entry.get("kind") == kind and norm(entry.get("word", "")) == target:
            return entry
    return None


def record(root, kind, word, source="", *, in_library=False):
    """Record an auto-learn observation. Returns (entry, promoted: bool)."""
    if kind not in FIELDS or not word:
        return None, False
    data = _load(root)
    entry = find_entry(data, kind, word)
    if entry is None:
        entry = {
            "kind": kind, "word": str(word), "source": str(source)[:120],
            "library": FIELDS[kind][2], "hits": 0, "promoted": False,
            "first_seen": _now(), "last_seen": _now(),
        }
        data["entries"].append(entry)
    entry["hits"] = int(entry.get("hits", 0)) + 1
    entry["last_seen"] = _now()
    entry["source"] = str(source)[:120] or entry.get("source", "")
    promoted = bool(entry.get("promoted")) or in_library or entry["hits"] >= data["promote_after"]
    if promoted:
        entry["promoted"] = True
    _save(root, data)
    return dict(entry), promoted


def mark_promoted(root, kind, word):
    """Mark an entry as already in the formal library (called after a manual write)."""
    data = _load(root)
    entry = find_entry(data, kind, word)
    if entry is None:
        return False
    entry["promoted"] = True
    _save(root, data)
    return True


def remove(root, kind, word):
    data = _load(root)
    target = norm(word)
    before = len(data["entries"])
    data["entries"] = [e for e in data["entries"]
                       if not (e.get("kind") == kind and norm(e.get("word", "")) == target)]
    _save(root, data)
    return before - len(data["entries"])
