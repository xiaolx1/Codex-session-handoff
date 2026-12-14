"""JSON bridge for the native Windows overlay."""
import argparse
import importlib.util
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
TRIGGERS = ('regular', 'phase_close', 'early_stop', 'post_compaction_high', 'compaction_count')
SERVERS = {}


def server(host):
    if host not in SERVERS:
        spec = importlib.util.spec_from_file_location('overlay_' + host, ROOT / 'codex-handoff/plugins/codex-handoff/bin/server.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        SERVERS[host] = module
    return SERVERS[host]


def codex_source(title, rows, *, chat_header=False):
    """Only an exact, unique title may select a source without user input."""
    desktop = [row for row in rows
               if not row.get('attached_thread_parent_id')
               and (row.get('source') == 'vscode' or row.get('originator') == 'Codex Desktop')]
    raw = title.strip().casefold()
    trusted = chat_header is True
    hint = raw if trusted else re.sub(r'\s+[-–—|]\s+codex$', '', raw)
    shell = not hint or (not trusted and hint == 'codex')
    matches = [] if shell else [
        row for row in desktop if row['display_title'].strip().casefold() in (raw, hint)]
    if len(matches) == 1:
        return matches[0], [], None
    reason = 'duplicate' if matches else 'shell' if shell else 'unknown'
    candidates = matches or desktop
    return None, [{key: row.get(key) for key in ('id', 'display_title', 'cwd', 'project_id', 'updated_at')}
                  for row in candidates], reason


def check_codex_source(title, rows, session_id, *, chat_header=False):
    match, _, _ = codex_source(title, rows, chat_header=chat_header)
    if not match or match['id'] != session_id:
        raise ValueError('当前会话已变化或有重名，请重新选择原会话。')


def status(host, title='', session_id=None, *, defer=None, source_token=None, chat_header=False, host_title=None):
    module = server(host)
    hook_status = module.delegation.preferences.status()
    resolution = 'id'
    rows = module.list_threads()
    if host_title is not None:
        check_codex_source(host_title, rows, session_id, chat_header=chat_header)
        resolution = 'title'
    if not session_id:
        match, choices, reason = codex_source(title, rows, chat_header=chat_header)
        if not match:
            message = {
                'duplicate': '有多个同名会话，请核对目录和会话编号。',
                'unknown': '未找到标题匹配的会话，请手动选择。',
                'shell': '未读到当前会话标题，请手动选择。',
            }[reason] if choices else '暂无可选择的 Codex 会话。'
            return dict(ok=True, id=None, title='', next_title='', resolution='choose', candidates=choices,
                        health={'compression_state': 'gray'}, can_execute=False, source_confirmed=False,
                        choice_reason=reason, message=message, **hook_status)
        resolution = 'title'
        session_id = match['id']
    options = {'thread_id': session_id, 'enabled': defer}
    if source_token:
        options['source_token'] = source_token
    data = module.source_status(options, {}, notify=True, threads=rows, defer=defer is not None)
    current = data['current']
    cwd = current['cwd']
    shown_title = current['display_title']
    health = dict(data['health'])
    for field in ('model', 'reasoning_effort'):
        if not health.get(field) and current.get(field):
            health[field] = current[field]
    extra = {key: data[key] for key in ('delegation', 'delegation_source', 'delegation_error') if key in data}
    preference_status = {**hook_status, **extra}
    return dict(ok=True, id=current['id'], title=shown_title,
                cwd=cwd, next_title=data['next_title'], resolution=resolution, health=health,
                can_execute=bool(data.get('source_confirmed')), delivery=data.get('delivery'),
                source_confirmed=data.get('source_confirmed', False), source_token=current.get('source_token'),
                project_id=current.get('project_id'),
                **preference_status)


def dispatch(args):
    if args.command == 'delegation-session':
        module = server('codex')
        if not args.id.strip() or not args.source_token.strip() or not args.host_title.strip():
            raise ValueError('请先确认唯一的当前会话。')
        rows = module.list_threads()
        matches = [row for row in rows if row['id'] == args.id]
        if len(matches) != 1:
            raise ValueError('当前会话已变化，请重新确认。')
        source = matches[0]
        if source.get('attached_thread_parent_id') or str(source.get('source', '')).lstrip().startswith('{"subagent'):
            raise ValueError('子会话不能修改日常分工。')
        check_codex_source(args.host_title, rows, args.id, chat_header=args.chat_header)
        if module.source_token(source) != args.source_token:
            raise ValueError('当前会话项目或目录已变化，请重新确认。')
        if args.value is not None:
            module.delegation.preferences.remember(args.id, args.value == 'on', 'session')
            state = dict(delegation=args.value == 'on', delegation_source='session')
        else:
            state = module.delegation.resolve(source.get('rollout_path') or '', session_id=args.id)
        preference_status = {**module.delegation.preferences.status(), **state}
        return dict(ok=True, id=args.id, **preference_status)
    if args.command == 'usage':
        usage = server('codex').get_usage(args.id)
        return dict(ok=False, message=usage['error']) if usage.get('error') else dict(ok=True, usage=usage)
    if args.command in ('status', 'defer', 'undefer'):
        pending = None if args.command == 'status' else args.command == 'defer'
        return status(args.host, getattr(args, 'title', None) or '', args.id, defer=pending,
                      source_token=args.source_token, chat_header=args.chat_header,
                      host_title=getattr(args, 'host_title', None))
    module = server(args.host)
    if args.command == 'progress':
        data = module.handoff_progress(args.id, resume_archive=True) if args.id else module.latest_handoff_progress()
        return dict(ok=True, **(data or {}))
    if args.command == 'sweep-archives':
        data = module.sweep_deferred_archives()
        return dict(ok=True, **data)
    options = {'thread_id': args.id,
               'max_turns': args.max_turns, 'custom_note': args.custom_note,
               'excluded_attempts': args.excluded_attempts}
    if getattr(args, 'delegation', None) is not None:
        if args.host != 'codex':
            raise ValueError('delegation 仅适用于 Codex')
        if args.command == 'execute' and args.retry_only:
            raise ValueError('继续交接仅使用原回执，不能修改 delegation')
        options['delegation'] = args.delegation == 'on'
    if args.trigger_type:
        options['trigger_type'] = args.trigger_type
    if args.target_title:
        options['target_title'] = args.target_title
    if args.source_token:
        options['source_token'] = args.source_token
    if args.host_title is not None:
        check_codex_source(args.host_title, module.list_threads(), args.id, chat_header=args.chat_header)
    create = args.command == 'execute'
    if create and args.retry_only:
        options['retry_only'] = True
    if create and getattr(args, 'progress_events', False):
        response = module.handle('handoff_execute', options, {}, report=emit_progress)
    else:
        response = module.handle('handoff_execute' if create else 'handoff_preview', options, {})
    data = response['structuredContent']
    ok = not response['isError']
    if create:
        confirmed = data.get('delivery_confirmed', False)
        if data.get('turn_completed'):
            message = '新会话已接手'
        else:
            message = '新会话已收到交接文档' if confirmed else '正在等待新会话接收交接文档'
        if data.get('archive_message'):
            message += '。' + data['archive_message']
        progress = {key: data[key] for key in ('stage', 'status', 'started_at', 'project_confirmed', 'delegation', 'delegation_source')
                    if key in data}
        return dict(ok=ok, mode='created' if data.get('url') else 'error',
                    id=data.get('threadId'), title=data.get('title'),
                    url=data.get('url'), queued=data.get('queued', ok), redacted_count=data.get('redacted_count', 0),
                    delivery_confirmed=confirmed, handoff_path=data.get('handoff_path'),
                    turn_completed=data.get('turn_completed', False), needs_retry=data.get('needs_retry', False),
                    model=data.get('model'), reasoning_effort=data.get('reasoning_effort'),
                    message=data.get('error') or data.get('warning') or data.get('message') or message, **progress)
    if not ok:
        return dict(ok=False, message=data.get('error') or '无法生成交接文档')
    extra = {key: data[key] for key in ('delegation', 'delegation_source') if key in data}
    return dict(ok=True, mode='preview',
                title=args.target_title or data.get('title') or data['next_title'], handoff_markdown=data['handoff_markdown'],
                handoff_path=data.get('handoff_path'), handoff_prompt=data.get('handoff_prompt'), redacted_count=data['redacted_count'],
                message='已生成预览', **extra)


def parser():
    root = argparse.ArgumentParser()
    subcommands = root.add_subparsers(dest='command', required=True)
    subcommands.add_parser('serve-status')
    preference = subcommands.add_parser('delegation-session')
    preference.add_argument('--host', required=True, choices=('codex',))
    preference.add_argument('--id', required=True)
    preference.add_argument('--source-token', required=True)
    preference.add_argument('--host-title', required=True)
    preference.add_argument('--chat-header', action='store_true')
    preference.add_argument('--value', choices=('on', 'off'))
    for command in ('usage', 'status', 'defer', 'undefer', 'preview', 'execute', 'progress', 'sweep-archives'):
        sub = subcommands.add_parser(command)
        sub.add_argument('--host', required=True, choices=('codex',))
        if command == 'sweep-archives':
            continue
        sub.add_argument('--id', required=command not in ('status', 'progress'))
        sub.add_argument('--source-token')
        if command == 'status':
            sub.add_argument('--title')
        if command in ('defer', 'undefer', 'preview', 'execute'):
            sub.add_argument('--host-title')
        if command in ('status', 'defer', 'undefer', 'preview', 'execute'):
            sub.add_argument('--chat-header', action='store_true')
        if command in ('usage', 'status', 'defer', 'undefer', 'progress'):
            continue
        if command == 'execute':
            sub.add_argument('--retry-only', action='store_true')
            sub.add_argument('--progress-events', action='store_true')
        sub.add_argument('--target-title')
        sub.add_argument('--delegation', choices=('on', 'off'))
        sub.add_argument('--trigger-type', choices=TRIGGERS)
        sub.add_argument('--max-turns', type=int, choices=range(6, 11), default=8)
        sub.add_argument('--custom-note', default='')
        sub.add_argument('--excluded-attempts', default='')
    return root


def emit_progress(progress):
    print('HANDOFF_PROGRESS ' + json.dumps(progress, ensure_ascii=True), file=sys.stderr, flush=True)


def guarded(operation):
    try:
        return operation()
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        message = str(exc) if type(exc) is ValueError else '无法读取会话状态或执行交接'
        return dict(ok=False, message=message)


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stdin.reconfigure(encoding='utf-8')
    try:
        args = parser().parse_args()
    except SystemExit as exc:
        if exc.code:
            print(json.dumps(dict(ok=False, message='Invalid bridge arguments')))
        return exc.code
    if args.command == 'serve-status':
        for line in sys.stdin:
            def probe():
                request = json.loads(line)
                return status(request['host'], request.get('title') or '', request.get('id'),
                              chat_header=request.get('chat_header'))
            print(json.dumps(guarded(probe), ensure_ascii=False), flush=True)
        return 0
    result = guarded(lambda: dispatch(args))
    if args.command == 'execute' and not result['ok'] and 'stage' not in result:
        result.update(stage='prepare', status='blocked')
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
