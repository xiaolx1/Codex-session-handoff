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


def codex_source(title, rows):
    """Only an exact, unique title may select a source without user input."""
    raw = title.strip().casefold()
    hint = re.sub(r'\s+[-–—|]\s+codex$', '', raw)
    matches = []
    if hint and hint != 'codex':
        matches = [row for row in rows if row['display_title'].strip().casefold() in (raw, hint)]
    if len(matches) == 1:
        return matches[0], []
    candidates = matches or rows
    return None, [{key: row.get(key) for key in ('id', 'display_title', 'cwd', 'project_id', 'updated_at')}
                  for row in candidates]


def status(host, title='', session_id=None, *, defer=None, source_token=None):
    module = server(host)
    resolution = 'id'
    rows = module.list_threads()
    desktop = [row for row in rows if row.get('source') == 'vscode' or row.get('originator') == 'Codex Desktop']
    if not session_id:
        if not desktop:
            raise ValueError('未找到可交接的 Codex Desktop 会话')
        match, choices = codex_source(title, desktop)
        if not match:
            return dict(ok=True, id=None, title='', next_title='', resolution='choose', candidates=choices,
                        health={'compression_state': 'gray'}, can_execute=False, source_confirmed=False,
                        message='请选择要交接的源会话')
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
    return dict(ok=True, id=current['id'], title=shown_title,
                cwd=cwd, next_title=data['next_title'], resolution=resolution, health=health,
                can_execute=bool(data.get('source_confirmed')), delivery=data.get('delivery'),
                source_confirmed=data.get('source_confirmed', False), source_token=current.get('source_token'),
                project_id=current.get('project_id'))


def dispatch(args):
    if args.command in ('status', 'defer', 'undefer'):
        pending = None if args.command == 'status' else args.command == 'defer'
        return status(args.host, getattr(args, 'title', None) or '', args.id, defer=pending, source_token=args.source_token)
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
    if args.trigger_type:
        options['trigger_type'] = args.trigger_type
    if args.target_title:
        options['target_title'] = args.target_title
    if args.source_token:
        options['source_token'] = args.source_token
    if args.host_title is not None:
        desktop = [row for row in module.list_threads()
                   if row.get('source') == 'vscode' or row.get('originator') == 'Codex Desktop']
        match, _ = codex_source(args.host_title, desktop)
        if not match or match['id'] != args.id:
            raise ValueError('源会话已变化或标题重复，请重新选择')
    create = args.command == 'execute'
    if create and args.retry_only:
        options['retry_only'] = True
    response = module.handle('handoff_execute' if create else 'handoff_preview', options, {})
    data = response['structuredContent']
    ok = not response['isError']
    if create:
        confirmed = data.get('delivery_confirmed', False)
        if data.get('turn_completed'):
            message = '首轮已确认接手'
        else:
            message = ('交接包已到达新会话' if confirmed else '交接包已入队，等待新会话接收')
        if data.get('archive_message'):
            message += '。' + data['archive_message']
        return dict(ok=ok, mode='created' if data.get('url') else 'error',
                    id=data.get('threadId'), title=data.get('title'),
                    url=data.get('url'), queued=data.get('queued', ok), redacted_count=data.get('redacted_count', 0),
                    delivery_confirmed=confirmed, handoff_path=data.get('handoff_path'),
                    turn_completed=data.get('turn_completed', False), needs_retry=data.get('needs_retry', False),
                    model=data.get('model'), reasoning_effort=data.get('reasoning_effort'),
                    message=data.get('error') or data.get('warning') or data.get('message') or message)
    if not ok:
        return dict(ok=False, message=data.get('error') or '无法生成交接文档')
    return dict(ok=True, mode='preview',
                title=args.target_title or data.get('title') or data['next_title'], handoff_markdown=data['handoff_markdown'],
                handoff_path=data.get('handoff_path'), handoff_prompt=data.get('handoff_prompt'), redacted_count=data['redacted_count'],
                message='已生成预览')


def parser():
    root = argparse.ArgumentParser()
    subcommands = root.add_subparsers(dest='command', required=True)
    subcommands.add_parser('serve-status')
    for command in ('status', 'defer', 'undefer', 'preview', 'execute', 'progress', 'sweep-archives'):
        sub = subcommands.add_parser(command)
        sub.add_argument('--host', required=True, choices=('codex',))
        if command == 'sweep-archives':
            continue
        sub.add_argument('--id', required=command not in ('status', 'progress'))
        sub.add_argument('--source-token')
        if command == 'status':
            sub.add_argument('--title')
        if command in ('status', 'defer', 'undefer', 'progress'):
            continue
        sub.add_argument('--host-title')
        if command == 'execute':
            sub.add_argument('--retry-only', action='store_true')
        sub.add_argument('--target-title')
        sub.add_argument('--trigger-type', choices=TRIGGERS)
        sub.add_argument('--max-turns', type=int, choices=range(6, 11), default=8)
        sub.add_argument('--custom-note', default='')
        sub.add_argument('--excluded-attempts', default='')
    return root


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
                return status(request['host'], request.get('title') or '', request.get('id'))
            print(json.dumps(guarded(probe), ensure_ascii=False), flush=True)
        return 0
    result = guarded(lambda: dispatch(args))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
