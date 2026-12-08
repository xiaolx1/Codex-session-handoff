"""Incremental JSONL health metrics shared by both MCP servers."""
import hashlib
import json
import os
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path


BREAKDOWN_META = (
    ('messages', '对话消息'),
    ('builtin_tools', '内置工具'),
    ('system_prompt', '系统提示词'),
    ('skills_plugins', '技能与插件'),
    ('subagents', '子代理'),
    ('mcp_tools', 'MCP 工具'),
    ('compaction_summary', '压缩摘要'),
)


def _fresh_buckets():
    return {key: 0 for key, _ in BREAKDOWN_META}


def _downsample_trend(points, compaction_indices, limit=64):
    total = len(points)
    if total == 0:
        return [], []
    if total <= limit:
        markers = sorted({idx for idx in compaction_indices if 0 <= idx < total})
        return list(points), markers
    keep = {0, total - 1}
    for idx in compaction_indices:
        if 0 <= idx < total:
            keep.add(idx)
            if idx > 0:
                keep.add(idx - 1)
    step = (total - 1) / (limit - 1)
    for slot in range(limit):
        keep.add(min(total - 1, round(slot * step)))
    ordered = sorted(keep)
    if len(ordered) > limit:
        # Preserve compaction boundaries and endpoints first, then evenly thin the rest.
        pinned = {0, total - 1} | {idx for idx in compaction_indices if 0 <= idx < total}
        others = [idx for idx in ordered if idx not in pinned]
        slots = max(0, limit - len(pinned))
        if slots == 0:
            interior = sorted(pinned - {0, total - 1})
            ordered = [0, *interior[-(limit - 2):], total - 1] if limit > 2 else [0, total - 1]
        else:
            picked = {others[min(len(others) - 1, round(i * (len(others) - 1) / max(1, slots - 1)))]
                      for i in range(slots)} if others else set()
            ordered = sorted(pinned | picked)
    sampled = [points[idx] for idx in ordered]
    marker_set = set()
    for idx in compaction_indices:
        if 0 <= idx < total:
            # Map each compaction index to the nearest sampled slot.
            pos = min(range(len(ordered)), key=lambda i: abs(ordered[i] - idx))
            marker_set.add(pos)
    return sampled, sorted(marker_set)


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
    reasoning_effort: str | None = None
    pending_recorded: bool = False
    turn_count: int = 0
    step_count: int = 0
    request_count: int = 0
    trend_points: list = field(default_factory=list)
    compaction_indices: list = field(default_factory=list)
    pending_compaction_marker: bool = False
    base_system_chars: int = 0
    base_skills_chars: int = 0
    active_buckets: dict = field(default_factory=_fresh_buckets)
    call_categories: dict = field(default_factory=dict)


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
        effort = row.get('effort') or payload.get('effort') or payload.get('reasoning_effort')
        if isinstance(effort, str) and effort:
            state.reasoning_effort = effort
        if endpoint == 'codex':
            if kind == 'session_meta':
                base = (payload.get('base_instructions') or {}).get('text') if isinstance(payload.get('base_instructions'), dict) else ''
                if isinstance(base, str) and base:
                    state.base_system_chars = max(state.base_system_chars, len(base))
            elif kind == 'event_msg':
                if payload_type == 'task_started':
                    state.turn_count += 1
                elif payload_type == 'item_completed':
                    state.step_count += 1
            elif kind == 'response_item':
                self._consume_codex_item(state, payload)
        elif endpoint == 'agy':
            if kind == 'user_input':
                state.turn_count += 1
            elif kind == 'planner_response':
                state.step_count += 1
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
                state.pending_compaction_marker = True
                state.active_buckets = _fresh_buckets()
                state.call_categories.clear()
                summary_text = reported.get('message') or reported.get('summary') or ''
                state.active_buckets['compaction_summary'] = (len(summary_text) if isinstance(summary_text, str) else 0) + 2000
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
        state.request_count += 1
        if state.pending_compaction_marker:
            state.compaction_indices.append(len(state.trend_points))
            state.pending_compaction_marker = False
        state.trend_points.append(total)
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

    @staticmethod
    def _item_size(payload):
        try:
            return len(json.dumps(payload, ensure_ascii=False))
        except (TypeError, ValueError):
            return 0

    def _consume_codex_item(self, state, payload):
        item_type = str(payload.get('type', '')).lower()
        if item_type == 'message':
            role = str(payload.get('role', '')).lower()
            content = payload.get('content')
            text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
            size = len(text)
            if not size:
                return
            if role in ('user', 'assistant'):
                if '<skills_instructions>' in text or '<plugins' in text:
                    state.base_skills_chars = max(state.base_skills_chars, size)
                elif '<environment_context>' in text or '<permissions instructions>' in text:
                    state.active_buckets['system_prompt'] += size
                else:
                    state.active_buckets['messages'] += size
            elif role in ('developer', 'system'):
                lowered = text.lower()
                if 'skill' in lowered or 'plugin' in lowered or 'mcp' in lowered:
                    state.base_skills_chars = max(state.base_skills_chars, size)
                else:
                    state.active_buckets['system_prompt'] += size
        elif item_type == 'additional_tools':
            state.base_skills_chars = max(state.base_skills_chars, self._item_size(payload))
        elif item_type in ('custom_tool_call', 'custom_tool_call_output',
                           'local_shell_call', 'local_shell_call_output', 'web_search_call'):
            state.active_buckets['builtin_tools'] += self._item_size(payload)
        elif item_type == 'function_call':
            ns = str(payload.get('namespace') or '')
            name = str(payload.get('name') or '')
            call_id = payload.get('call_id')
            if name in ('spawn_agent', 'send_input', 'wait', 'close_agent') or (ns == 'codex_app' and name == 'create_thread'):
                bucket = 'subagents'
            elif ns.startswith('mcp') or name.startswith('mcp__') or (ns and ns != 'codex_app'):
                bucket = 'mcp_tools'
            else:
                bucket = 'builtin_tools'
            if isinstance(call_id, str) and call_id:
                state.call_categories[call_id] = bucket
                if len(state.call_categories) > 512:
                    state.call_categories.clear()
            state.active_buckets[bucket] += self._item_size(payload)
        elif item_type == 'function_call_output':
            call_id = payload.get('call_id')
            bucket = state.call_categories.get(call_id, 'builtin_tools') if isinstance(call_id, str) else 'builtin_tools'
            state.active_buckets[bucket] += self._item_size(payload)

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
        breakdown = self._estimated_breakdown(state)
        trend, markers = _downsample_trend(state.trend_points, state.compaction_indices)
        return dict(state=lamp, context_state=water, handoff_pending=pending, manual_pending=manual,
                    compression_state=compression_state,
                    context_ratio=ratio if water != 'gray' else None, reasons=reasons, trigger_type=trigger,
                    byte_offset=state.byte_offset, compaction_count=count, count_incomplete=state.count_incomplete,
                    awaiting_post_compaction=state.awaiting_post_compaction,
                    post_compaction_input_tokens=baseline, current_input_tokens=state.current_input_tokens,
                    model_context_window=state.model_context_window, recent_cache_rounds=rounds,
                    cache_averages=averages, yellow_once_active=water == 'yellow' and active,
                    yellow_already_notified=water == 'yellow' and notified,
                    orange_once_active=water == 'orange' and active,
                    model=state.model, reasoning_effort=state.reasoning_effort,
                    turn_count=state.turn_count, step_count=state.step_count, request_count=state.request_count,
                    context_breakdown=breakdown, context_trend=trend, compaction_markers=markers)

    @staticmethod
    def _estimated_breakdown(state):
        total_tokens = state.current_input_tokens or 0
        if not total_tokens:
            return []
        weights = dict(state.active_buckets)
        weights['system_prompt'] = weights.get('system_prompt', 0) + state.base_system_chars
        weights['skills_plugins'] = weights.get('skills_plugins', 0) + state.base_skills_chars
        total_chars = sum(weights.values())
        if not total_chars:
            return []
        window = state.model_context_window or total_tokens
        items = []
        for key, label in BREAKDOWN_META:
            chars = weights.get(key, 0)
            if chars <= 0:
                continue
            tokens = max(1, round(total_tokens * chars / total_chars))
            pct = round(100 * tokens / window, 1) if window else 0.0
            items.append({'key': key, 'label': label, 'tokens': tokens, 'pct': pct})
        items.sort(key=lambda item: item['tokens'], reverse=True)
        return items
