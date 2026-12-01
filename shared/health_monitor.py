"""Incremental JSONL health metrics shared by both MCP servers."""
import hashlib
import json
import os
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class LogState:
    byte_offset: int = 0
    size: int = 0
    mtime_ns: int = 0
    identity: tuple = ()
    checkpoint: bytes = b''
    compaction_count: int = 0
    in_compaction_burst: bool = False
    awaiting_post_compaction: bool = False
    post_compaction_input_tokens: int | None = None
    current_input_tokens: int | None = None
    model_context_window: int = 0
    recent_cache_rounds: deque = field(default_factory=lambda: deque(maxlen=6))
    notified: set = field(default_factory=set)
    compaction_ids: set = field(default_factory=set)
    prior_compactions: int = 0
    count_incomplete: bool = False
    last_usage_key: tuple | None = None
    model: str | None = None
    pending_recorded: bool = False


def integer(value):
    return value if type(value) is int and value >= 0 else 0


class HealthMonitor:
    def __init__(self, *, yellow_ratio=.60, prepare_ratio=.80, compaction_limit=5,
                 state_dir=None):
        self.logs = OrderedDict()
        self.yellow_ratio = yellow_ratio
        self.prepare_ratio = max(yellow_ratio, prepare_ratio)
        self.compaction_limit = compaction_limit
        self.state_dir = Path(state_dir) if state_dir else None

    @classmethod
    def from_environment(cls):
        def setting(name, default, maximum=None):
            try:
                value = type(default)(os.environ.get(name, default))
                if value > 0 and (maximum is None or value <= maximum):
                    return value
            except ValueError:
                pass
            return default

        warning = setting('HANDOFF_CONTEXT_WARNING_RATIO', .60, 1)
        if 'HANDOFF_CONTEXT_WARNING_RATIO' not in os.environ:
            legacy = setting('HANDOFF_YELLOW_RATIO', .40, 1)
            if legacy != .40:
                warning = legacy
        location = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local/share')
        return cls(yellow_ratio=warning,
                   prepare_ratio=setting('HANDOFF_CONTEXT_PREPARE_RATIO', .80, 1),
                   compaction_limit=setting('HANDOFF_COMPACTION_LIMIT',
                       setting('HANDOFF_ORANGE_COMPACTION_COUNT', 5)),
                   state_dir=os.environ.get('HANDOFF_HEALTH_STATE_DIR') or location / 'SessionHandoff/health')

    def ratio(self, state):
        if state.current_input_tokens is None or not state.model_context_window:
            return None
        return state.current_input_tokens / state.model_context_window

    def pending_path(self, key):
        if not self.state_dir or not key:
            return None
        digest = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        return self.state_dir / (digest + '.pending')

    def consume(self, state, row, endpoint):
        if not isinstance(row, dict):
            return
        kind = str(row.get('type', '')).lower()
        payload = row.get('payload')
        payload = payload if isinstance(payload, dict) else {}
        payload_type = str(payload.get('type', '')).lower()
        variants = (row, payload)
        reported = next((record for record in variants if str(record.get('type', '')).lower()
                         in ('compacted', 'context_compacted', 'compaction_completed')), None)
        model = row.get('model') or payload.get('model')
        if isinstance(model, str) and model and model != state.model:
            if state.model is not None:
                state.current_input_tokens = None
                state.model_context_window = 0
                state.last_usage_key = None
            state.model = model
        if reported is not None and str(reported.get('status', '')).lower() not in (
                'failed', 'failure', 'started', 'running', 'cancelled', 'canceled', 'error'):
            operation = reported.get('compaction_id') or reported.get('operation_id') or reported.get('id')
            marker_id = str(operation or row.get('timestamp') or '')
            duplicate = marker_id and marker_id in state.compaction_ids
            if marker_id:
                state.compaction_ids.add(marker_id)
            if not duplicate and (not state.in_compaction_burst or operation):
                state.compaction_count += 1
                state.in_compaction_burst = state.awaiting_post_compaction = True
                state.post_compaction_input_tokens = None
        total_usage = None
        if endpoint == 'codex' and kind == 'event_msg' and payload.get('type') == 'token_count':
            info = payload.get('info')
            if not isinstance(info, dict):
                return
            total_usage = info.get('total_token_usage')
            usage = info.get('last_token_usage')
            if not isinstance(usage, dict):
                return
            total = integer(usage.get('input_tokens'))
            cached = min(total, integer(usage.get('cached_input_tokens', usage.get('cache_read_input_tokens'))))
            uncached = total - cached
            window = integer(info.get('model_context_window'))
            has_cache = any(key in usage for key in ('cached_input_tokens', 'cache_read_input_tokens'))
        else:
            return
        if not total:
            return
        usage_key = (total, cached, window, row.get('step_index'), payload.get('turn_id'), total_usage)
        if state.awaiting_post_compaction and usage_key == state.last_usage_key:
            return
        state.last_usage_key = usage_key
        if window:
            state.model_context_window = window
        state.current_input_tokens = total
        if state.awaiting_post_compaction:
            state.post_compaction_input_tokens = total
            state.awaiting_post_compaction = state.in_compaction_burst = False
            ratio = self.ratio(state)
            if ratio is not None and ratio < self.yellow_ratio:
                state.notified.clear()
        if has_cache:
            state.recent_cache_rounds.append(dict(total_input=total, cached_input=cached,
                uncached_input=uncached, cache_hit_pct=round(100 * cached / total, 1)))
        else:
            state.recent_cache_rounds.append(None)

    def scan(self, path, endpoint):
        key = (endpoint, os.path.normcase(str(Path(path).resolve()))) if path else None
        state = self.logs.get(key) or self.fresh(endpoint)
        if not key:
            return state
        try:
            with Path(path).open('rb') as stream:
                stat = os.fstat(stream.fileno())
                identity = stat.st_dev, stat.st_ino
                if state.identity != identity or stat.st_size < state.size:
                    state = self.reset(state, endpoint)
                elif (stat.st_size, stat.st_mtime_ns) == (state.size, state.mtime_ns):
                    return state
                elif state.checkpoint:
                    stream.seek(state.byte_offset - len(state.checkpoint))
                    if stream.read(len(state.checkpoint)) != state.checkpoint:
                        state = self.reset(state, endpoint)
                stream.seek(state.byte_offset)
                while line := stream.readline():
                    if not line.endswith(b'\n'):
                        break
                    state.byte_offset = stream.tell()
                    try:
                        row = json.loads(line)
                    except (ValueError, UnicodeError):
                        state.count_incomplete = True
                        continue
                    self.consume(state, row, endpoint)
                stream.seek(max(0, state.byte_offset - 128))
                state.checkpoint = stream.read(min(128, state.byte_offset))
                state.identity, state.size, state.mtime_ns = identity, stat.st_size, stat.st_mtime_ns
        except FileNotFoundError:
            state = self.reset(state, endpoint)
            state.count_incomplete = True
        self.logs[key] = state
        self.logs.move_to_end(key)
        if len(self.logs) > 64:
            self.logs.popitem(last=False)
        return state

    def fresh(self, endpoint):
        return LogState()

    def reset(self, old, endpoint):
        fresh = self.fresh(endpoint)
        fresh.prior_compactions = max(old.prior_compactions, old.compaction_count)
        fresh.count_incomplete = bool(old.identity) or old.count_incomplete
        fresh.pending_recorded = old.pending_recorded
        fresh.notified = old.notified.copy()
        return fresh

    def defer_handoff(self, path, endpoint, enabled=True):
        if not path:
            raise ValueError('无法识别会话日志路径')
        marker = self.pending_path((endpoint, os.path.normcase(str(Path(path).resolve()))))
        if marker is None:
            raise ValueError('无法保存待交接状态')
        manual = marker.with_suffix('.manual')
        if enabled:
            manual.parent.mkdir(parents=True, exist_ok=True)
            manual.touch(exist_ok=True)
        else:
            manual.unlink(missing_ok=True)

    def status(self, path, endpoint, *, trigger_type=None, notify=False):
        state = self.scan(path, endpoint)
        baseline = state.post_compaction_input_tokens
        count = max(state.prior_compactions, state.compaction_count)
        key = (endpoint, os.path.normcase(str(Path(path).resolve()))) if path else None
        marker = self.pending_path(key)
        persisted = marker is not None and marker.is_file()
        manual = marker is not None and marker.with_suffix('.manual').is_file()
        state.pending_recorded |= count >= self.compaction_limit or persisted
        pending = manual or state.pending_recorded
        if count >= self.compaction_limit and not persisted and marker is not None:
            try:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch(exist_ok=True)
                persisted = True
            except OSError:
                pass
        if persisted:
            state.count_incomplete |= count < self.compaction_limit
            count = max(count, self.compaction_limit)

        ratio = self.ratio(state)
        water = ('gray' if ratio is None or state.awaiting_post_compaction else 'orange'
                 if ratio >= self.prepare_ratio else 'yellow' if ratio >= self.yellow_ratio else 'green')
        reasons = {
            'gray': ['等待有效上下文读数'],
            'yellow': ['上下文偏高，可继续当前工作'],
            'orange': ['准备收尾，当前步骤结束时确认进度已记录'],
            'green': [],
        }[water]
        if state.awaiting_post_compaction:
            reasons.append('等待压后读数')
        if state.count_incomplete:
            reasons.append(f'计数不完整，已确认至少 {count} 次')
        if pending:
            reasons.insert(0, '建议当前回合结束后交接' if not manual else '已标记待交接')
            if manual:
                reasons.insert(1, '准备好时点击「交接」')
            if count >= self.compaction_limit:
                reasons.insert(1, f'累计压缩已达 {self.compaction_limit} 次')
            if marker is not None and not persisted and not manual:
                reasons.append('待交接状态未能保存到本机')
        lamp = 'red' if pending else water
        compression_state = ('red' if pending or count >= 5 else 'orange' if count == 4
                             else 'yellow' if count == 3 else 'green')
        trigger = trigger_type if trigger_type in ('phase_close', 'early_stop') else 'compaction_count' if count >= self.compaction_limit else 'regular'
        active = water in ('yellow', 'orange') and water not in state.notified
        notified = water in state.notified
        if notify and active:
            state.notified.add(water)
        rounds = [row for row in state.recent_cache_rounds if row is not None]
        averages = {key: round(sum(row[key] for row in rounds) / len(rounds), 1)
                    for key in rounds[0]} if rounds else {}
        if rounds:
            averages['cache_hit_pct'] = round(100 * sum(r['cached_input'] for r in rounds)
                                               / sum(r['total_input'] for r in rounds), 1)
        return dict(state=lamp, context_state=water, handoff_pending=pending, manual_pending=manual,
                    compression_state=compression_state,
                    context_ratio=ratio if water != 'gray' else None, reasons=reasons, trigger_type=trigger,
                    byte_offset=state.byte_offset, compaction_count=count, count_incomplete=state.count_incomplete,
                    awaiting_post_compaction=state.awaiting_post_compaction,
                    post_compaction_input_tokens=baseline, current_input_tokens=state.current_input_tokens,
                    model_context_window=state.model_context_window, recent_cache_rounds=rounds,
                    cache_averages=averages, yellow_once_active=water == 'yellow' and active,
                    yellow_already_notified=water == 'yellow' and notified,
                    orange_once_active=water == 'orange' and active)
