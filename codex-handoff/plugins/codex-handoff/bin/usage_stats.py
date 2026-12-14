"""On-demand, local-only Codex usage. The cache contains derived numbers, never text.

Input includes archived and subagent rollouts. Cache writes are transactional and
incremental; a partial final JSONL line is retried on the next open. No background
worker or state database mutation is involved.
"""
from __future__ import annotations

import datetime as dt
import bisect
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time

_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


def _identifier(value, fallback="未知"):
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else fallback


def _number(value):
    return max(0, int(value)) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else 0


def _usage(value):
    value = value if isinstance(value, dict) else {}
    # output_tokens already includes reasoning_output_tokens. Cached is a subset.
    inp = _number(value.get("input_tokens"))
    return [inp, min(inp, _number(value.get("cached_input_tokens"))), _number(value.get("output_tokens"))]


def _stamp(value):
    try:
        if isinstance(value, (float, int)):
            result = float(value)
        else:
            result = dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        # Validate platform representability before accepting numeric reset dates.
        dt.datetime.fromtimestamp(result)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, AttributeError, OverflowError, OSError):
        return None


def _key(*values):
    return hashlib.sha256(json.dumps(values, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def _local(value):
    return dt.datetime.fromtimestamp(value).astimezone().strftime("%m-%d %H:%M")


def _local_full(value):
    return dt.datetime.fromtimestamp(value).astimezone().strftime("%Y-%m-%d %H:%M %z")


def _open_cache(home):
    folder = home / "session-handoff"
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "usage-stats-v2.sqlite", timeout=120)
    db.execute("PRAGMA busy_timeout=120000")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, offset INTEGER, size INTEGER,
          mtime INTEGER, prefix TEXT, state TEXT);
        CREATE TABLE IF NOT EXISTS records(source TEXT, id TEXT, t REAL, thread TEXT,
          model TEXT, inp INTEGER, cached INTEGER, out INTEGER, modern INTEGER, PRIMARY KEY(source,id));
        CREATE TABLE IF NOT EXISTS speeds(source TEXT, id TEXT, t REAL, thread TEXT,
          turn TEXT, model TEXT, tokens INTEGER, seconds REAL, PRIMARY KEY(source,id));
        CREATE TABLE IF NOT EXISTS limits(source TEXT, id TEXT, t REAL, minutes REAL,
          reset REAL, used REAL, PRIMARY KEY(source,id));
        CREATE TABLE IF NOT EXISTS matches(source TEXT, signature TEXT, modern INTEGER,
          legacy_id TEXT, PRIMARY KEY(source,signature));
        CREATE INDEX IF NOT EXISTS speeds_source_turn ON speeds(source,turn);
    """)
    return db


def _refresh(db, home):
    # Unchanged opens never acquire a writer lock. DirEntry
    # avoids a separate pathlib stat and a database query for every file.
    def scan(folder, relative, failed):
        # Preserve pathlib.rglob's directory/file discovery order, including
        # conflicting copies of an ID, while scanning each directory once.
        def entries_at(path, name):
            try:
                with os.scandir(path) as stream:
                    return list(stream)
            except FileNotFoundError:
                return []
            except OSError:
                failed.append(name)
                return []
        def matching(entries, relative):
            for entry in entries:
                if os.path.normcase(entry.name).endswith(".jsonl"):
                    yield os.path.join(relative, entry.name), entry
        entries = entries_at(folder, relative)
        yield from matching(entries, relative)
        stack = [(entries, relative)]
        while stack:
            entries, relative = stack.pop()
            for entry in entries:
                name = os.path.join(relative, entry.name)
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    failed.append(name)
                    continue
                if is_dir:
                    children = entries_at(entry.path, name)
                    yield from matching(children, name)
                    stack.append((children, name))
    def inventory_rows(rows):
        paths, inventory, failed = set(), [], []
        problems = 0
        for directory in ("sessions", "archived_sessions"):
            for name, entry in scan(home / directory, directory, failed):
                paths.add(name)
                try:
                    inventory.append((name, Path(entry.path), entry.stat()))
                except OSError:
                    problems += 1
        # Inaccessible subtrees are unknown, not evidence of deletion.
        paths.update(name for name in rows if any(name.startswith(folder+os.sep) for folder in failed))
        return paths, inventory, problems+len(failed)
    rows = {r[0]: r[1:] for r in db.execute("SELECT path,offset,size,mtime,prefix,state FROM files")}
    paths, inventory, problems = inventory_rows(rows)
    if paths == rows.keys() and all(name in rows and rows[name][1:3] == (stat.st_size, stat.st_mtime_ns) for name, _, stat in inventory):
        return problems
    db.execute("BEGIN IMMEDIATE")
    try:
        # Another refresh may have committed while this connection waited.
        rows = {r[0]: r[1:] for r in db.execute("SELECT path,offset,size,mtime,prefix,state FROM files")}
        paths, inventory, problems = inventory_rows(rows)
        for name, file, stat in inventory:
            savepoint = False
            try:
                row = rows.get(name)
                if row and row[1] == stat.st_size and row[2] == stat.st_mtime_ns:
                    continue
                db.execute("SAVEPOINT usage_file")
                savepoint = True
                with file.open("rb") as stream:
                    prefix = hashlib.sha256(stream.read(min(4096, stat.st_size))).hexdigest()
                    # A small file's prefix naturally grows; reset is safe and cheap.
                    reset = not row or row[0] > stat.st_size or row[3] != prefix
                    if reset:
                        for table in ("records", "speeds", "limits", "matches"):
                            db.execute("DELETE FROM " + table + " WHERE source=?", (name,))
                        ids = _UUID.findall(file.stem)
                        state = {"thread": ids[-1] if ids else file.stem, "model": "未知", "turn_models": {}}
                        offset = 0
                    else:
                        offset, state = row[0], json.loads(row[4])
                    stream.seek(offset)
                    while True:
                        line = stream.readline()
                        if not line or not line.endswith(b"\n"):
                            break
                        offset = stream.tell()
                        # No message/reasoning body is inspected for statistics.
                        head = line[:350]
                        if not any(tag in head for tag in (b'"session_meta"', b'"turn_context"', b'"token_usage_record"', b'"token_count"', b'"item_completed"')):
                            continue
                        if b'"item_completed"' in head and b'"AgentMessage"' not in head:
                            continue
                        try:
                            record = json.loads(line)
                            _record(db, name, record, state)
                        except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
                            state["damaged"] = True
                    db.execute("INSERT OR REPLACE INTO files VALUES(?,?,?,?,?,?)", (name, offset, stat.st_size, stat.st_mtime_ns, prefix, json.dumps(state)))
                db.execute("RELEASE usage_file")
            except OSError:
                if savepoint:
                    db.execute("ROLLBACK TO usage_file")
                    db.execute("RELEASE usage_file")
                problems += 1
        for name in rows:
            if name not in paths:
                for table in ("files", "records", "speeds", "limits", "matches"):
                    db.execute("DELETE FROM " + table + " WHERE " + ("path" if table == "files" else "source") + "=?", (name,))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return problems


def _record(db, source, record, state):
    if not isinstance(record, dict):
        raise ValueError("invalid record")
    p = record.get("payload") or {}
    if not isinstance(p, dict):
        raise ValueError("invalid payload")
    kind = record.get("type")
    stamp = _stamp(record.get("timestamp"))
    if kind == "session_meta":
        state["thread"] = _identifier(p.get("id"), state["thread"])
        return
    if kind == "turn_context":
        state["model"] = _identifier(p.get("model"), state["model"])
        if _identifier(p.get("turn_id"), ""):
            state["turn_models"][p["turn_id"]] = state["model"]
        return
    if stamp is None:
        state["damaged"] = True
        return
    thread = _identifier(p.get("thread_id"), state["thread"])
    turn = _identifier(p.get("turn_id"), "")
    model = _identifier(p.get("model"), state["turn_models"].get(turn) or state["model"])
    if kind == "token_usage_record":
        if not isinstance(p.get("usage"), dict):
            raise ValueError("invalid usage")
        use = _usage(p.get("usage"))
        rid = p.get("response_id")
        ident = _key("request", thread, rid) if rid else _key("modern", stamp, thread, use)
        db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?,?,?,?,?,?,1)", (source, ident, stamp, thread, model, *use))
        if isinstance(p.get("thread_token_usage"), dict):
            signature = _key(_usage(p["thread_token_usage"]))
            match = db.execute("SELECT legacy_id FROM matches WHERE source=? AND signature=?", (source, signature)).fetchone()
            if match and match[0]:
                db.execute("DELETE FROM records WHERE source=? AND id=?", (source, match[0]))
            db.execute("INSERT OR REPLACE INTO matches VALUES(?,?,1,NULL)", (source, signature))
        state["modern"] = [stamp, use]
        if turn:
            state["turn_models"][turn] = model
            db.execute("UPDATE speeds SET model=? WHERE source=? AND turn=?", (model, source, turn))
        state["model"] = model
    elif kind == "event_msg" and p.get("type") == "token_count":
        rate = p.get("rate_limits") or {}
        rate = rate if isinstance(rate, dict) else {}
        if rate.get("limit_id") == "codex":
            for slot in ("primary", "secondary"):
                value = rate.get(slot) or {}
                if not isinstance(value, dict):
                    continue
                minutes, reset, used = value.get("window_minutes"), _stamp(value.get("resets_at")), value.get("used_percent")
                if isinstance(minutes, (float, int)) and math.isfinite(minutes) and 0 < minutes <= 525600 and reset and _stamp(reset-minutes*60) is not None:
                    used = float(used) if isinstance(used, (float, int)) and math.isfinite(used) and 0 <= used <= 100 else None
                    db.execute("INSERT OR REPLACE INTO limits VALUES(?,?,?,?,?,?)", (source, _key(stamp, minutes, reset), stamp, minutes, reset, used))
        info = p.get("info") or {}
        if not isinstance(info, dict):
            raise ValueError("invalid info")
        total = _usage(info.get("total_token_usage")) if info.get("total_token_usage") is not None else None
        last = _usage(info.get("last_token_usage")) if info.get("last_token_usage") is not None else None
        previous = state.get("total")
        state["total"] = total or previous
        signature = _key(total) if total is not None else None
        if signature and db.execute("SELECT 1 FROM matches WHERE source=? AND signature=? AND modern=1", (source, signature)).fetchone():
            return
        if total is not None and total == previous:
            return
        modern = state.get("modern")
        if modern and 0 <= stamp - modern[0] < 10 and (last == modern[1] or total == modern[1] or (total and previous and [max(0, a-b) for a,b in zip(total,previous)] == modern[1])):
            return
        if previous is not None and total is not None and all(a >= b for a,b in zip(total, previous)):
            use = [a-b for a,b in zip(total, previous)]
        else:
            use = last or total
            if total and (previous is not None or last is None or total != last):
                state["incomplete"] = True
        if use is None:
            return
        use[1] = min(use[0], use[1])
        # Old logs copied into a fork retain timestamps. Don't count them twice.
        ident = _key("legacy", stamp, use)
        db.execute("INSERT OR IGNORE INTO records VALUES(?,?,?,?,?,?,?,?,0)", (source, ident, stamp, thread, model, *use))
        if signature:
            db.execute("INSERT OR REPLACE INTO matches VALUES(?,?,0,?)", (source, signature, ident))
    elif kind == "event_msg" and p.get("type") == "item_completed":
        item = p.get("item") or {}
        if not isinstance(item, dict):
            raise ValueError("invalid item")
        if item.get("type") != "AgentMessage":
            return
        tokens = _number(p.get("content_token_count"))
        start, end = p.get("started_at_ms"), p.get("completed_at_ms")
        if not isinstance(start, (float, int)) or not isinstance(end, (float, int)) or not math.isfinite(start) or not math.isfinite(end):
            return
        seconds = (end-start)/1000
        if tokens <= 0 or seconds < .1 or seconds > 3600 or tokens/seconds > 2000:
            return
        ident = _key("speed", thread, item.get("id"), start, end)
        db.execute("INSERT OR REPLACE INTO speeds VALUES(?,?,?,?,?,?,?,?)", (source, ident, stamp, thread, turn, model, tokens, seconds))


def _periods(now, limits):
    local_now = dt.datetime.fromtimestamp(now).astimezone()
    # Construct local midnights separately, so DST days can be 23 or 25 hours.
    date = local_now.date()
    midnight = lambda day: dt.datetime.combine(day, dt.time()).astimezone().timestamp()
    windows = [("session", "本会话（仅本线程）", None, now, None, None, None)]
    by_minutes = {}
    for stamp, minutes, reset, used in limits:
        if stamp <= now:
            if minutes not in by_minutes or stamp > by_minutes[minutes][0]:
                by_minutes[minutes] = (stamp, reset, used)
    for index, minutes in enumerate(sorted(by_minutes, reverse=True)):
        stamp, reset, used = by_minutes[minutes]
        start = reset - minutes*60
        current = start <= now < reset
        key = "current" if index == 0 else "current_" + str(int(minutes))
        if not current:
            key = "expired" if index == 0 else "expired_" + str(int(minutes))
        label = "当前额度周期" if current else "最近已知额度周期（已过期）"
        if len(by_minutes) > 1:
            label += "（%g小时）" % (minutes/60)
        windows.append((key, label, start, reset, used if current else None, reset, stamp))
        # Service reset timestamps drift by a few seconds. Retain the latest
        # snapshot of a cycle, rather than showing that week several times.
        tolerance = min(300, minutes*6)
        historical = sorted(((s,r,u) for s,m,r,u in limits if m == minutes and r <= start+tolerance and s <= now), reverse=True)
        cycles = []
        for candidate in historical:
            if not any(abs(candidate[1]-cycle[1]) <= tolerance for cycle in cycles):
                cycles.append(candidate)
        allowed_end = start
        history_index = 0
        for old_stamp, old_reset, old_used in sorted(cycles, key=lambda x:x[1], reverse=True):
            if old_reset > allowed_end+tolerance:
                continue
            # Normalize tiny drift at adjacent boundaries; do not extrapolate
            # across a missing real historical cycle.
            contiguous = abs(old_reset-allowed_end) <= tolerance
            boundary = allowed_end if contiguous else old_reset
            label = "上个额度周期" if history_index == 0 and abs(boundary-start) <= tolerance else "历史周期"
            history_key = "previous" if index == 0 else "previous_"+str(int(minutes))
            if history_index:
                history_key += "_"+str(history_index+1)
            windows.append((history_key, label+" · "+_local(boundary-minutes*60).split()[0], boundary-minutes*60, boundary, old_used, old_reset, old_stamp))
            allowed_end = boundary-minutes*60
            history_index += 1
            if history_index >= 4:
                break
    windows.extend([
        ("today", "今天", midnight(date), now, None, None, None),
        ("yesterday", "昨天", midnight(date-dt.timedelta(days=1)), midnight(date), None, None, None),
        ("week", "近7天（滚动）", now-7*86400, now, None, None, None),
    ])
    return windows


def get_usage(thread_id, *, codex_home=None, now=None):
    """Return panel contract; optional home/clock are for isolated deterministic tests."""
    now = time.time() if now is None else float(now)
    home = Path(codex_home or os.environ.get("CODEX_HOME") or Path.home()/".codex")
    db = _open_cache(home)
    try:
        errors = _refresh(db, home)
        # All statistics queries share a consistent snapshot during concurrent opens.
        db.execute("BEGIN")
        records = db.execute("SELECT t,thread,model,inp,cached,out,modern FROM records GROUP BY id HAVING t <= ?", (now,)).fetchall()
        # Future-dated requests must not suppress usable legacy history either.
        modern_threads = {row[1] for row in records if row[6]}
        # Modern request records are authoritative for a thread. Event snapshots
        # can reflect a different cumulative scope (e.g. model/account switches),
        # so matching their totals alone is insufficient to prevent double counts.
        mixed = any(not row[6] and row[1] in modern_threads for row in records)
        records = [row for row in records if row[6] or row[1] not in modern_threads]
        speeds = db.execute("SELECT t,thread,model,tokens,seconds FROM speeds GROUP BY id").fetchall()
        limits = db.execute("SELECT t,minutes,reset,used FROM limits GROUP BY id").fetchall()
        incomplete = any(s.get("incomplete") or s.get("damaged") for (value,) in db.execute("SELECT state FROM files") for s in (json.loads(value),))
    finally:
        db.close()
    periods = []
    earliest = min((r[0] for r in records), default=None)
    history_count = sum(r[2] != "codex-auto-review" for r in records)
    history_start = min((r[0] for r in records if r[2] != "codex-auto-review"), default=None)
    windows = _periods(now, limits)
    windows.append(("all_time", "历史累计", None, now, None, None, None))
    # Disjoint timestamp segments resolve overlapping windows once. Each record
    # then visits only the windows it contributes to, rather than rescanning the
    # complete history for every period (including empty historical windows).
    boundaries = sorted({bound for w in windows[1:-1] for bound in w[2:4]})
    segments = [()] + [tuple(i for i, w in enumerate(windows[1:-1], 1) if w[2] <= bound < w[3]) for bound in boundaries]
    totals = [{} for _ in windows]
    auto_totals = [0 for _ in windows]
    def bucket(index, model):
        models = totals[index]
        b = models.get(model)
        if b is None:
            b = models[model] = {"model": model, "input": 0, "cached": 0, "output": 0, "total": 0, "tps": None, "samples": 0, "_tokens": 0, "_seconds": 0.0}
        return b
    def targets(stamp, thread):
        if thread == thread_id:
            yield 0
        yield len(windows)-1
        yield from segments[bisect.bisect_right(boundaries, stamp)]
    for stamp, thread, model, inp, cached, out, modern in records:
        for index in targets(stamp, thread):
            if index and model == "codex-auto-review":
                auto_totals[index] += inp+out
                continue
            b = bucket(index, model)
            b["input"] += inp
            b["cached"] += cached
            b["output"] += out
            b["total"] += inp+out
    for stamp, thread, model, tokens, seconds in speeds:
        if stamp > now:
            continue
        for index in targets(stamp, thread):
            if index and model == "codex-auto-review":
                continue
            b = bucket(index, model)
            b["samples"] += 1
            b["_tokens"] += tokens
            b["_seconds"] += seconds
    for index, (key, label, start, end, used, reset, snapshot) in enumerate(windows):
        models = totals[index]
        auto_review_total = auto_totals[index]
        tokens = sum(b["_tokens"] for b in models.values())
        seconds = sum(b["_seconds"] for b in models.values())
        for b in models.values():
            model_tokens, model_seconds = b.pop("_tokens"), b.pop("_seconds")
            b["tps"] = round(model_tokens/model_seconds, 2) if model_seconds else None
        result = {"key": key, "label": label, "range": "本线程全部可用记录" if start is None else _local(start)+" – "+_local(end),
                  **{field: sum(b[field] for b in models.values()) for field in ("input", "cached", "output", "total", "samples")},
                  "tps": round(tokens/seconds, 2) if seconds else None, "used_percent": used,
                  "auto_review_total": auto_review_total,
                  "reset": _local_full(reset) if reset else "",
                  "models": sorted(models.values(), key=lambda b: b["total"], reverse=True)}
        if key == "all_time":
            # Zero is a measured value only when an actual token record exists;
            # speed-only samples do not establish a token-usage baseline.
            result.update(has_data=bool(history_count), record_count=history_count,
                          range=dt.datetime.fromtimestamp(history_start).astimezone().strftime("%Y-%m-%d")+" 至今" if history_start is not None else "未记录")
        if used is not None and reset:
            result["snapshot"] = _local_full(snapshot) if snapshot is not None else ""
        if start is not None and (earliest is None or earliest > start):
            result["label"] += " · 本机覆盖不全"
        periods.append(result)
    notes = ["本机主/子/归档会话；本会话仅本线程。输入含缓存、输出含推理；TPS为可见文字加权速度。"]
    notes.append("周期与日期统计已排除自动审批。")
    notes.append("额度为日志快照，与本机统计范围可能不同；缺历史周期不估算。")
    if mixed:
        notes.append("混合格式优先逐请求记录，较早旧段可能缺失。")
    if incomplete or errors:
        notes.append("存在截断、累计基线或不可读记录，统计可能不全。")
    if not speeds:
        notes.append("没有有效可见文字速度样本。")
    return {"as_of": _local_full(now), "periods": periods, "note": "".join(notes)}
