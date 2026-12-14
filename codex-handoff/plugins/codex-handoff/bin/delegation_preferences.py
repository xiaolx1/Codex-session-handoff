"""Atomic content-free daily delegation preferences; Python standard library only."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

HOOK_VERSION = 2


def root():
    return Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'session-handoff'


def _read(path):
    try:
        if path.stat().st_size > 8192:
            raise ValueError('分工配置文件过大')
        for attempt in range(6):
            try:
                value = json.loads(path.read_text(encoding='utf-8'))
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, UnicodeError) as exc:
        raise ValueError('无法读取分工配置，请检查文件权限或格式') from exc
    if not isinstance(value, dict):
        raise ValueError('分工配置格式无效')
    return value


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, prefix='.delegation-', delete=False) as stream:
            name = stream.name
            json.dump(value, stream, separators=(',', ':'))
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(6):
            try:
                os.replace(name, path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except OSError as exc:
        raise ValueError('无法保存分工配置，请检查文件权限') from exc
    finally:
        if name:
            try:
                Path(name).unlink(missing_ok=True)
            except OSError:
                pass


def status():
    """Hook observation only; no default or fallback across conversations."""
    error = None
    try:
        marker = _read(root() / 'delegation-hook.json')
    except ValueError:
        marker = None
        error = '无法读取分工 hook 状态'
    result = dict(delegation_hook='active' if marker == {'version': HOOK_VERSION} else 'pending')
    if error:
        result['delegation_error'] = error
    return result


def observe_hook():
    path = root() / 'delegation-hook.json'
    try:
        current = _read(path)
    except ValueError:
        current = None
    if current != {'version': HOOK_VERSION}:
        _write(path, {'version': HOOK_VERSION})


def _session_path(session_id):
    if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 1024:
        return None
    return root() / 'delegation-sessions' / (hashlib.sha256(session_id.encode('utf-8')).hexdigest() + '.json')


def remember(session_id, enabled, source):
    path = _session_path(session_id)
    if path is None or type(enabled) is not bool or source not in ('chat', 'inherited', 'manual', 'session'):
        raise ValueError('请确认有效的当前会话与分工开关')
    _write(path, dict(enabled=enabled, source=source, revision=time.time_ns()))


def session_state(session_id):
    path = _session_path(session_id)
    value = _read(path) if path else None
    if value is None:
        return None
    if type(value.get('enabled')) is not bool or type(value.get('revision')) is not int or not 0 < value['revision'] < 10 ** 30 or value.get('source') not in ('chat', 'inherited', 'manual', 'session'):
        raise ValueError('会话分工配置格式无效')
    return dict(delegation=value['enabled'], delegation_source=value['source'], revision=value['revision'])
