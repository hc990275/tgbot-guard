"""Read-only, dependency-free presentation of the bot's existing runtime log."""

import hashlib
import json
import re
from collections import deque
from pathlib import Path

LOG_RECORD_LIMIT = 60
# CorrelationFilter appends " trace_id=<hex>" to the whole log record. On a compact
# review line with no 内容= suffix this token lands inside the trailing 群组= JSON
# (and with continuation lines it may sit mid-message), breaking json.loads.
# Strip only that exact 24-hex token before parsing; the raw record stays intact.
_CORRELATION_TRACE = re.compile(r"\s+trace_id=[a-f0-9]{24}\b")
_TIMESTAMP = r"(?P<timestamp>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:[,.]\d{1,6})?)"
_LEVEL = r"(?P<level>DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL|FATAL|NOTSET)"
_FILE_HEADER = re.compile(_TIMESTAMP + r"\s+" + _LEVEL + r"\s+(?P<module>\S+?):\s?(?P<message>.*)$")
_CONSOLE_HEADER = re.compile(_TIMESTAMP + r"\s+-\s+(?P<module>\S+)\s+-\s+" + _LEVEL + r"\s+-\s?(?P<message>.*)$")
_REVIEW = re.compile(
    r"^(?P<kind>进群|发言|杀神)\s*\|\s*(?P<nickname>.*?)\s*\|\s*"
    r"(?P<verdict>正常|广告|待复核|白名单人|白名单词|白名单|跳过审核|拦截)\s*\|\s*"
    r"(?P<detail>.*?)\s*\|\s*(?P<elapsed>\d+(?:\.\d+)?s)"
    r"(?:[ \t]*\|[ \t]*群组=(?P<group_context>[^\n]*?))?"
    r"(?:[ \t]*\|[ \t]*内容=(?P<content>[^\n]*))?"
    r"(?:\s*\n.*)?$",
    re.DOTALL,
)
_AUDIT = re.compile(r"审核|verdict\s*=|封禁|黑名单|拦截", re.IGNORECASE)
_SYSTEM_ACTION = re.compile(r"已确保用户永久封禁|目标已被永久封禁|独立封禁 API|存证记录|黑名单库已沉淀|已成功同步存证|超时封禁失败|封禁 API 失败", re.IGNORECASE)
_EXCEPTION = re.compile(r"Traceback \(most recent call last\)|\b\w*(?:Error|Exception):", re.IGNORECASE)
_GOD_SYNC = re.compile(r"杀神.*(?:同步|拉取|增量|调度|Worker|god_banned|已从杀神|录入杀神|移除用户)", re.IGNORECASE)
_GOD_SYNC_SUMMARY = re.compile(r"同步完成.*新增\s*\d+\s*人", re.IGNORECASE)


def _header(line):
    return _FILE_HEADER.match(line) or _CONSOLE_HEADER.match(line)


def _iter_blocks(lines):
    """Keep continuation lines (including tracebacks) attached to their header."""
    block = []
    for line in lines:
        line = line.rstrip("\r\n")
        if _header(line) and block:
            yield "\n".join(block)
            block = []
        if block or line.strip():
            block.append(line)
    if block:
        yield "\n".join(block)


def _parse_record(sequence, raw):
    first, _, continuation = raw.partition("\n")
    header = _header(first)
    timestamp = header["timestamp"] if header else ""
    level = header["level"] if header else ""
    module = header["module"] if header else ""
    message = header["message"] if header else first
    if continuation:
        message += "\n" + continuation
    # Drop the appended correlation token wherever the filter placed it, before
    # the compact-review regex parses 群组=/内容=. The original raw text is kept.
    message = _CORRELATION_TRACE.sub("", message)

    severity = "info"
    if level in {"ERROR", "CRITICAL", "FATAL"} or _EXCEPTION.search(message):
        severity = "error"
    elif level in {"WARNING", "WARN"}:
        severity = "warning"
    review = _REVIEW.match(message)
    god_sync = bool(_GOD_SYNC.search(message) and _GOD_SYNC_SUMMARY.search(message)) if not review else False
    sync_noise = not review and bool(_GOD_SYNC.search(message)) and not god_sync
    record = {
        "id": hashlib.sha256(f"{sequence}\0{raw}".encode("utf-8")).hexdigest()[:20],
        "timestamp": timestamp,
        "level": level,
        "module": module,
        "kind": "杀神" if god_sync else "系统",
        "nickname": "杀神" if god_sync else "",
        "group": "杀神云端" if god_sync else "",
        "group_id": "",
        "verdict": level or "记录",
        "detail": message.split("\n", 1)[0],
        "elapsed": "",
        "severity": severity,
        "tone": "danger" if severity == "error" else ("warning" if severity == "warning" else "neutral"),
        "audit": bool(review or god_sync) or (bool(_AUDIT.search(message)) and not _SYSTEM_ACTION.search(message)),
        "system": not bool(review or god_sync) or sync_noise,
        "raw": raw,
        "content": (review["content"] or "").strip() if review else "",
    }
    if review:
        record.update({key: review[key].strip() for key in ("kind", "nickname", "verdict", "detail", "elapsed")})
        if review["group_context"]:
            try:
                group = json.loads(review["group_context"])
                if isinstance(group, dict):
                    if isinstance(group.get("name"), str):
                        record["group"] = group["name"]
                    group_id = group.get("id", "")
                    if not isinstance(group_id, bool) and isinstance(group_id, (str, int)) and re.fullmatch(r"-?[0-9]{1,20}", str(group_id)):
                        record["group_id"] = str(group_id)
            except (ValueError, TypeError):
                pass  # An invalid suffix must not hide the audit record.
        detail = record["detail"].removeprefix("-/")
        record["detail"] = {"whitelist": "白名单完全匹配", "history>5": "发言记录 > 5，跳过审核"}.get(detail, detail)
        record["tone"] = {
            "正常": "success", "白名单": "success", "白名单人": "success", "白名单词": "success",
            "广告": "danger", "拦截": "danger", "待复核": "warning", "跳过审核": "neutral",
        }.get(record["verdict"], "neutral")
    return record


def _sort_key(timestamp):
    if not timestamp:
        return ""
    normalized = timestamp.replace(",", ".")
    base, _, fraction = normalized.partition(".")
    return base + "." + fraction.ljust(6, "0")


def _recent_logs(lines, limit):
    if not 1 <= limit <= 200:
        raise ValueError("Log record limit must be between 1 and 200")
    recent = deque(enumerate(_iter_blocks(lines)), maxlen=limit)
    records = [(sequence, _parse_record(sequence, raw)) for sequence, raw in recent]
    records.sort(key=lambda item: (_sort_key(item[1]["timestamp"]), item[0]), reverse=True)
    return {
        "logs": "\n".join(raw for _, raw in recent),  # Legacy text stays chronological.
        "records": [record for _, record in records],
        "order": "desc",
        "limit": limit,
    }


def parse_recent_logs(text: str, limit: int = LOG_RECORD_LIMIT) -> dict:
    return _recent_logs(text.splitlines(), limit)


def read_recent_logs(path: Path, limit: int = LOG_RECORD_LIMIT) -> dict:
    # Stream the rotated file instead of loading all historical lines into memory.
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        return _recent_logs(stream, limit)
