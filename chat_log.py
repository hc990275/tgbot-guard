"""定时群报的数据：分群每日流水、小时摘要和播报窗口。"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from env_config import atomic_write

BJ = timezone(timedelta(hours=8))
DATA_REL = Path('data') / 'chat'


def beijing_now():
    return datetime.now(BJ)


def beijing_iso(ts=None):
    return datetime.fromtimestamp(ts, BJ).isoformat(timespec='seconds') if ts else \
        beijing_now().isoformat(timespec='seconds')


def chat_dir(root, chat_id):
    return Path(root) / DATA_REL / str(int(chat_id))


def day_path(root, chat_id, ts=None):
    stamp = datetime.fromtimestamp(ts, BJ).strftime('%Y-%m-%d') if ts else beijing_now().strftime('%Y-%m-%d')
    return chat_dir(root, chat_id) / f'{stamp}.jsonl'


def hourly_path(root, chat_id, ts):
    stamp = datetime.fromtimestamp(ts, BJ).strftime('%Y%m%d-%H')
    return chat_dir(root, chat_id) / 'hourly' / f'{stamp}.json'


def _append(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False) + '\n'
    with open(path, 'a', encoding='utf-8') as handle:
        handle.write(line)
        handle.flush()


def record(root, chat_id, chat_title, user, text, msg_id=0, reply_to=0, ts=None):
    """写入本群流水，供小时小结和群报使用。"""
    ts = float(ts or time.time())
    event = {
        'ts': ts,
        'iso': beijing_iso(ts),
        'chat_id': int(chat_id),
        'chat_title': str(chat_title or '')[:120],
        'user_id': int(getattr(user, 'id', 0) or 0),
        'name': str(getattr(user, 'full_name', '') or getattr(user, 'first_name', '') or '')[:80],
        'username': str(getattr(user, 'username', '') or '')[:64],
        'role': 'user',
        'text': str(text or '')[:4000],
        'msg_id': int(msg_id or 0),
        'reply_to': int(reply_to or 0),
    }

    _append(day_path(root, chat_id, ts), event)
    return event


def _read_jsonl(path, since=None, until=None, *, strict=False):
    rows = []
    if not path.exists():
        return rows
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    ts = row.get('ts') if isinstance(row, dict) else None
                    if type(ts) not in (int, float):
                        continue
                except ValueError:
                    continue
                if (since is not None and ts < since) or (until is not None and ts >= until):
                    continue
                rows.append(row)
    except OSError:
        if strict:
            raise
        return rows
    return rows


def state_path(root, chat_id):
    return chat_dir(root, chat_id) / 'state.json'


def load_state(root, chat_id):
    path = state_path(root, chat_id)
    try:
        data = json.loads(path.read_text('utf-8'))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(root, chat_id, **changes):
    path = state_path(root, chat_id)
    data = load_state(root, chat_id)
    data.update(changes)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), 'utf-8')
    os.replace(tmp, path)
    return data


def window_start(root, chat_id):
    """上一轮清理时间；没有记录时退回当天 00:00，避免读到旧数据。"""
    value = load_state(root, chat_id).get('window_start')
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    midnight = beijing_now().replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight.timestamp()


def day_records(root, chat_id, since=None, *, until=None):
    """按 ts 升序返回群流水，起点包含、截止时间不包含。"""
    since = window_start(root, chat_id) if since is None else float(since)
    rows = []
    for path in sorted(chat_dir(root, chat_id).glob('*.jsonl')):
        rows.extend(_read_jsonl(path, since=since, until=until))
    rows.sort(key=lambda row: float(row.get('ts') or 0))
    return rows


def save_hourly(root, chat_id, ts, payload):
    path = hourly_path(root, chat_id, ts)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), 'utf-8')
    os.replace(tmp, path)


def load_hourly(root, chat_id):
    items = []
    for path in sorted((chat_dir(root, chat_id) / 'hourly').glob('*.json')):
        try:
            items.append(json.loads(path.read_text('utf-8')))
        except (OSError, ValueError):
            continue
    return items


def clear(root, chat_id, *, until, report_done):
    """关闭已汇总的窗口；不能清掉生成/发送期间进入下一窗口的消息。"""
    save_state(root, chat_id, window_start=until, report_done=report_done, report_at=until)
    base = chat_dir(root, chat_id)
    removed = []
    cutoff_day = datetime.fromtimestamp(until, BJ).strftime('%Y-%m-%d')
    for path in base.glob('*.jsonl'):
        if path.stem > cutoff_day:
            continue
        try:
            if path.stem == cutoff_day and (rows := _read_jsonl(path, since=until, strict=True)):
                atomic_write(path, ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows))
            else:
                path.unlink()
                removed.append(path.name)
        except OSError:
            pass
    cutoff_hour = datetime.fromtimestamp(until, BJ).strftime('%Y%m%d-%H')
    for folder in (base / 'users', base / 'hourly'):
        if not folder.exists():
            continue
        for path in folder.glob('*'):
            if folder.name == 'hourly' and path.stem >= cutoff_hour:
                continue
            try:
                path.unlink()
                removed.append(str(path.relative_to(base)))
            except OSError:
                pass
    return removed
