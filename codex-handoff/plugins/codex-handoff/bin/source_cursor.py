"""Detect source conversation changes between taking a snapshot and archiving it."""
import hashlib
import json
import os
from pathlib import Path
import re

from shared.handoff_core import redact_secrets


_WRAPPER = re.compile(
    r'<(environment_context|INSTRUCTIONS|permissions instructions|CONTEXT_SUMMARY|'
    r'AGENTS\.md|skills_instructions|skill|app-context|system_message|additional_metadata)'
    r'\b[^>]*>.*?</\1>', re.I | re.S)
_TEST = re.compile(
    r'(?:^|[;&\n]|\s-Command\s+)\s*["\x27]?(?:(?:python(?:3|\.exe)?|py)\s+'
    r'(?:(?:-X\s+\S+|-\S+)\s+)*-m\s+)?(unittest|pytest|npm (?:run )?test|node --test|'
    r'dotnet test|go test|cargo test|mvn test|vitest|jest|npx playwright test)\b', re.I)


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _visible(text, role):
    if isinstance(text, list):
        text = '\n'.join(p['text'] for p in text if isinstance(p, dict) and isinstance(p.get('text'), str))
    if not isinstance(text, str):
        return ''
    text = _WRAPPER.sub('', text)
    text = re.sub(r'(?m)^# AGENTS\.md instructions[^\n]*', '', text).strip()
    if role == 'assistant':
        # Ignore a short receipt from the origin's handoff skill, not e.g. a late test report.
        short = re.sub(r'\[[^]\n]*\]\(codex://threads/[^)]+\)', '新会话', text)
        short = re.sub(r'\[[^]\n]*\]\([^)\n]*handoff\.md\)', '交接文件', short)
        short = re.sub(r'[*_\s]+', '', short)
        if re.fullmatch(r'(?:已(?:完成)?交接|交接(?:完成|成功)|已创建新会话)'
                        r'(?:至|到|给|为|[，、。·：]|新会话|原会话|旧会话|交接文件|交接包|已|将|自动|归档|送达)*[！!]?', short):
            return ''
    return redact_secrets(text)[0]


def _test_result(item, calls):
    # Only emit a known runner and numeric exit status. Never forward commands or tool output.
    kind = str(item.get('type', '')).lower().replace('_', '')
    call_id = _sha(str(item['call_id']).encode()) if item.get('call_id') else None
    if kind == 'functioncall' and item.get('name') in ('exec_command', 'shell_command', 'shell'):
        args = item.get('arguments')
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                return
        if isinstance(args, dict) and call_id:
            match = _TEST.search(str(args.get('cmd') or args.get('command') or ''))
            if match:
                calls[call_id] = match[1].lower()
    elif kind == 'functioncalloutput':
        runner = calls.pop(call_id, None)
        if runner:
            code = re.search(r'(?im)^(?:Process exited with code |Exit code:\s*)(-?\d+)\s*$',
                             str(item.get('output') or '')[:1024])
            if code:
                return runner, int(code[1])
    elif kind in ('commandexecution', 'execcommandend'):
        command = item.get('command')
        if isinstance(command, list):
            command = ' '.join(map(str, command))
        match = _TEST.search(str(command or ''))
        code = item.get('exit_code', item.get('exitCode'))
        if match and type(code) is int:
            return match[1].lower(), code


def _read_record(record, calls):
    kind = record.get('type')
    p = record.get('payload')
    if kind not in ('event_msg', 'response_item') or not isinstance(p, dict):
        return
    item = p.get('item') if p.get('type') == 'item_completed' else p
    if not isinstance(item, dict):
        return
    tag = str(item.get('type', '')).lower().replace('_', '')
    if tag == 'taskstarted':
        return 'boundary', ''
    if tag == 'taskcomplete':
        return 'assistant', _visible(item.get('last_agent_message'), 'assistant')
    role = {'usermessage': 'user', 'agentmessage': 'assistant'}.get(tag)
    if tag == 'message' and item.get('role') in ('user', 'assistant'):
        role = item['role']
    if role and (kind == 'event_msg' or tag == 'message'):
        if role == 'assistant' and item.get('phase') not in (None, 'final_answer'):
            return
        return role, _visible(item.get('content') or item.get('message'), role)
    result = _test_result(item, calls)
    if result:
        return 'assistant', '测试命令 {} 退出码 {}'.format(*result)


def _boundary(stream, offset):
    # A replaced log can be longer than the original. Check file identity and the
    # bytes at the join, without scanning an entire multi-megabyte rollout again.
    stat = os.fstat(stream.fileno())
    if stat.st_size < offset:
        raise ValueError('原会话日志已截断，请重新核对交接内容。')
    stream.seek(0)
    head = stream.read(min(offset, 4096))
    start = max(len(head), offset - 4096)
    stream.seek(start)
    return [str(stat.st_dev), str(stat.st_ino), _sha(head + stream.read(offset - start))]


def _scan(rollout_path, checkpoint):
    path = Path(rollout_path)
    messages = []
    with path.open('rb') as stream:
        end = stream.seek(0, os.SEEK_END)
        if checkpoint is None:
            # Seed duplicate detection and outstanding test calls from a bounded tail.
            stream.seek(max(0, end - 65536))
            if stream.tell():
                if not stream.readline().endswith(b'\n'):
                    raise ValueError('原会话日志尾行尚未写完。')
            last, calls = None, {}
        else:
            offset = checkpoint.get('byte_offset')
            if type(offset) is not int or offset < 0 or checkpoint.get('boundary') != _boundary(stream, offset):
                raise ValueError('原会话日志与交接快照不匹配，暂时保留原会话。')
            last = checkpoint.get('last')
            calls = dict(checkpoint.get('calls') or {})
        while stream.tell() < end:
            line = stream.readline(end - stream.tell())
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError as exc:
                if checkpoint is None and stream.tell() < end:
                    continue
                raise ValueError('原会话日志尚未写完或无法解析，暂时保留原会话。') from exc
            if not isinstance(row, dict):
                continue
            event = _read_record(row, calls)
            if not event:
                continue
            role, text = event
            if role == 'boundary':
                last = None
                calls.clear()
            elif text:
                digest = _sha((role + '\0' + text).encode('utf-8'))
                if digest != last:
                    messages.append({'role': role, 'text': text})
                last = digest
        boundary = _boundary(stream, end)
        stat = os.fstat(stream.fileno())
        if stat.st_size != end or not os.path.samestat(path.stat(), stat):
            raise ValueError('原会话日志仍在更新，请重新核对。')
        return {'byte_offset': end, 'boundary': boundary, 'last': last, 'calls': calls}, messages


def capture(rollout_path):
    """Keep a serializable cursor only, never the original message or tool payload."""
    return _scan(rollout_path, None)[0]


def changes(rollout_path, checkpoint):
    """Return the advanced cursor and redacted delta. Commit only after delivery."""
    if not isinstance(checkpoint, dict):
        raise ValueError('缺少原会话日志交接位置。')
    return _scan(rollout_path, checkpoint)
