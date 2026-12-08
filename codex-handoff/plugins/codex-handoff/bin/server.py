"""Codex Desktop handoff through read-only state and official CLI operations."""
import hashlib
import json
import ntpath
import os
import queue
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import closing, contextmanager
from pathlib import Path

BIN = Path(__file__).resolve().parent
REPO = BIN.parents[3]
sys.path.insert(0, str(REPO if (REPO / 'shared/health_monitor.py').is_file() and (REPO / 'AGENTS.md').is_file() else BIN))
from shared.handoff_core import compute_next_version_title, redact_secrets, render_handoff_markdown
from shared.health_monitor import HealthMonitor
from shared.handoff_core import prepare_delivery
from shared.handoff_file import HandoffStore, is_handoff_opening
from shared.mcp_stdio import StdioServer

MONITOR = HealthMonitor.from_environment()

URI = 'ui://session-handoff/panel.html'
HANDOFF_MODEL = 'gpt-6.2-sol'
HANDOFF_EFFORT = 'medium'
SIDEBAR_GRACE_SECONDS = 15


def delivery_digest(text):
    return hashlib.sha256(text.replace('\r\n', '\n').rstrip().encode('utf-8')).hexdigest()


def normalize_path(value):
    value = str(value or '')
    if value.startswith('\\\\?\\UNC\\'):
        return '\\\\' + value[8:]
    return value[4:] if value.startswith('\\\\?\\') else value


def path_key(value):
    value = normalize_path(value)
    return ntpath.normcase(ntpath.normpath(value)) if os.name == 'nt' else os.path.normpath(value)


def display_title(row):
    return (row.get('name') or '').strip() or (row.get('title') or '').split('\n')[0][:60].strip() or row['id']


def list_threads():
    db = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'state_5.sqlite'
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as connection:
        connection.row_factory = sqlite3.Row
        rows = [dict(row) for row in connection.execute('SELECT * FROM threads WHERE archived = 0')]
    threads = []
    for row in rows:
        if str(row.get('source', '')).lstrip().startswith('{"subagent') or row.get('thread_source') == 'guardian_review':
            continue
        row['cwd'] = normalize_path(row.get('cwd'))
        row['rollout_path'] = normalize_path(row.get('rollout_path'))
        row['display_title'] = display_title(row)
        threads.append({
            'id': row['id'],
            'display_title': row['display_title'],
            'cwd': row['cwd'],
            'rollout_path': row['rollout_path'],
            'project_id': row.get('project_id'),
            'originator': row.get('originator'),
            'source': row.get('source'),
            'approval_mode': row.get('approval_mode'),
            'model': row.get('model'),
            'reasoning_effort': row.get('reasoning_effort'),
            'updated_at': row.get('updated_at'),
        })
    return sorted(threads, key=lambda row: row.get('updated_at') or 0, reverse=True)


def same_project(source, other):
    return bool(source.get('cwd') and path_key(source['cwd']) == path_key(other.get('cwd'))) or bool(
        source.get('project_id') and source['project_id'] == other.get('project_id'))


def visible_text(text):
    summaries = re.findall(r'<CONTEXT_SUMMARY>(.*?)</CONTEXT_SUMMARY>', text, re.S)
    for tag in ('environment_context', 'INSTRUCTIONS', 'permissions instructions', 'CONTEXT_SUMMARY'):
        text = re.sub(r'<'+tag+r'\b[^>]*>.*?</'+tag+r'>', '', text, flags=re.S | re.I)
    text = re.sub(r'# AGENTS\.md instructions\s*', '', text)
    return text.strip(), summaries


def content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(part.get('text', '') for part in content if isinstance(part, dict))
    return ''


def native_message(record):
    """Read native chat messages and the narrowly scoped Codex creation envelope."""
    if not isinstance(record, dict) or not isinstance(record.get('payload'), dict):
        return None, ''
    payload = record['payload']
    source = record.get('type')
    kind = payload.get('type')
    if source == 'event_msg' and kind in ('user_message', 'agent_message'):
        return ('user' if kind == 'user_message' else 'assistant'), payload.get('message', '')
    completed = source == 'event_msg' and kind == 'item_completed'
    item = payload.get('item') if completed else payload
    if not isinstance(item, dict):
        return None, ''
    if source == 'response_item' and kind == 'message' and payload.get('role') in ('user', 'assistant'):
        return payload['role'], content_text(payload.get('content'))
    item_kind = str(item.get('type', '')).replace('_', '').lower()
    if completed and item_kind in ('usermessage', 'agentmessage'):
        role = 'user' if item_kind == 'usermessage' else 'assistant'
        return role, content_text(item.get('content') or item.get('message'))
    if ((completed or source == 'response_item') and item_kind == 'functioncalloutput'
            and item.get('namespace') == 'codex_app' and item.get('name') == 'create_thread'):
        body = item.get('output')
        if isinstance(body, str):
            match = re.fullmatch(
                r'\s*<codex_delegation>\s*<source_thread_id>[^<]+</source_thread_id>\s*'
                r'<input>(.*)</input>\s*</codex_delegation>\s*', body, re.S)
            if match:
                return 'user', '[Codex 创建聊天时的委托输入]\n' + match[1]
    return None, ''


def read_rollout(rollout_path, max_turns=8, *, health=None):
    if not 6 <= int(max_turns) <= 10:
        raise ValueError('max_turns 必须为 6~10')
    turns = []
    user_requirements = {}
    from_handoff = False
    recent_offsets = deque(maxlen=160)
    summaries = deque(maxlen=3)
    path = Path(normalize_path(rollout_path))
    # Keep all original user requirements, with bounded assistant evidence.
    with path.open(encoding='utf-8', errors='replace') as stream:
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line:
                break
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            payload = record.get('payload') or {}
            if not isinstance(payload, dict):
                continue
            kind = payload.get('type', '')
            if record.get('type') in ('context_compacted', 'compacted') or kind in ('context_compacted', 'compacted'):
                summary = payload.get('message') or payload.get('summary') or ''
                if isinstance(summary, str) and summary:
                    summaries.append(summary[:5000])
            role, text = native_message(record)
            if not isinstance(text, str):
                continue
            text, extracted = visible_text(text)
            if role == 'user' and text:
                if is_handoff_opening(text):
                    from_handoff = from_handoff or not user_requirements
                    continue
                user_requirements.setdefault(text, None)
            if role == 'assistant' and from_handoff and not user_requirements:
                continue
            for summary in extracted:
                summaries.append(summary[:5000])
            if role and text:
                recent_offsets.append(offset)
        if recent_offsets:
            stream.seek(recent_offsets[0])
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                role, text = native_message(record)
                if role is None:
                    continue
                if not isinstance(text, str):
                    continue
                text, _ = visible_text(text)
                if not text or is_handoff_opening(text):
                    continue
                # Preserve user constraints through the global handoff budget.
                if role == 'assistant' and len(text) > 3000:
                    text = text[:3000] + '\n[消息已截断]'
                message = {'role': role, 'text': text}
                if not turns or turns[-1] != message:
                    turns.append(message)
    starts = [i for i, turn in enumerate(turns) if turn['role'] == 'user']
    if len(starts) > max_turns:
        turns = turns[starts[-max_turns]:]
    health = health or MONITOR.status(path, 'codex')
    used, window = health['current_input_tokens'] or 0, health['model_context_window']
    compactions = health['compaction_count']
    percent = f'{used / window * 100:.1f}%' if window else '未知'
    metrics = f'{used / 1000:g}K / {window / 1000:g}K ({percent}), compactions={compactions}'
    return {'turns': turns, 'requirements': list(user_requirements), 'summary': '\n\n'.join(dict.fromkeys(summaries)),
            'context_usage': {'input_tokens': used, 'model_context_window': window, 'compactions': compactions, 'display': metrics}}


def locate_codex():
    configured = os.environ.get('CODEX_CLI_PATH')
    if configured:
        if not Path(configured).is_file():
            raise ValueError('CODEX_CLI_PATH 文件不存在')
        return configured
    local = Path(os.environ.get('LOCALAPPDATA', str(Path.home() / 'AppData/Local')))
    candidates = list((local / 'OpenAI/Codex/bin').glob('*/codex.exe'))
    if candidates:
        return str(max(candidates, key=lambda path: path.stat().st_mtime))
    executable = shutil.which('codex')
    if not executable:
        raise ValueError('未找到 codex CLI')
    return executable


def cli_command(executable):
    # Python entrypoints allow portable standard-library test stubs.
    return [sys.executable, '-X', 'utf8', executable] if executable.lower().endswith('.py') else [executable]


class AppServer:
    def __init__(self, executable):
        self.process = subprocess.Popen(cli_command(executable) + ['app-server', '--stdio'],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', bufsize=1)
        self.responses = queue.Queue()
        self.sequence = 0
        self.reader = threading.Thread(target=self.read_responses, daemon=True)
        self.reader.start()

    def read_responses(self):
        try:
            for line in self.process.stdout:
                try:
                    self.responses.put(json.loads(line))
                except ValueError:
                    continue
        finally:
            self.responses.put(None)

    def send(self, method, params, notification=False):
        self.sequence += 1
        message = {'jsonrpc': '2.0', 'method': method, 'params': params}
        if not notification:
            message['id'] = self.sequence
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + '\n')
        self.process.stdin.flush()
        if notification:
            return None
        deadline = time.monotonic() + 30
        while True:
            response = self.responses.get(timeout=max(0, deadline - time.monotonic()))
            if response is None:
                raise RuntimeError('app-server 提前退出')
            if response.get('id') == message['id']:
                if 'error' in response:
                    detail = response['error'].get('message') if isinstance(response['error'], dict) else str(response['error'])
                    raise RuntimeError(f'app-server 请求失败: {detail}' if detail else 'app-server 请求失败')
                return response.get('result', {})

    def reply_error(self, request_id, message):
        reply = {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': -32000, 'message': message}}
        self.process.stdin.write(json.dumps(reply, ensure_ascii=False) + '\n')
        self.process.stdin.flush()

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        self.reader.join(timeout=2)
        self.process.stdout.close()


def source_status(arguments, meta, *, notify=False, threads=None, defer=False):
    if threads is None:
        threads = list_threads()
    thread_id = arguments.get('thread_id') or meta.get('threadId') or meta.get('thread_id')
    source = next((row for row in threads if row['id'] == thread_id), None) if thread_id else next(iter(threads), None)
    if not source:
        raise ValueError('未找到可交接源线程')
    siblings = [row for row in threads if same_project(source, row)]
    title = compute_next_version_title(source['display_title'], [row['display_title'] for row in siblings])[0]
    receipt = read_delivery_receipt(source)
    if receipt:
        title = receipt['title']
    if defer:
        MONITOR.defer_handoff(source['rollout_path'], 'codex', arguments.get('enabled', True))
    health = MONITOR.status(source['rollout_path'], 'codex', trigger_type=arguments.get('trigger_type'), notify=notify)
    data = {'current': source, 'threads': siblings, 'recent_threads': threads[:50], 'next_title': title, 'health': health}
    if receipt:
        target = receipt['target']
        data['delivery'] = {'title': title, 'url': f'codex://threads/{target}' if target else '',
                            'queued': bool(receipt.get('queued'))}
    return data



def handoff_store():
    return HandoffStore(os.environ.get('CODEX_HOME') or Path.home() / '.codex')


def preview(arguments, meta, data=None):
    data = data or source_status(arguments, meta)
    source = data['current']
    store = handoff_store()
    task_id = store.resolve(source['id'])
    handoff_path = store.path(task_id)
    previous = store.previous_sections(task_id)
    rollout = read_rollout(source['rollout_path'], int(arguments.get('max_turns', 8)), health=data['health'])
    markdown, count = render_handoff_markdown(endpoint='Codex Desktop', current_title=source['display_title'],
        conversation_id=source['id'], next_title=arguments.get('target_title') or data['next_title'],
        project_id=source.get('project_id') or '', workspace_path=source['cwd'],
        summary=rollout['summary'], turns=rollout['turns'], custom_note=arguments.get('custom_note', ''),
        trigger_type=arguments.get('trigger_type') or data['health']['trigger_type'],
        excluded_attempts=arguments.get('excluded_attempts', ''), health=data['health'], task_id=task_id,
        requirements=rollout['requirements'], previous=previous)
    return {**data, 'context_usage': rollout['context_usage'], 'handoff_markdown': markdown, 'redacted_count': count,
            'task_id': task_id, 'handoff_path': str(handoff_path), 'handoff_exists': handoff_path.is_file()}


def desktop_project_settings():
    home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))).resolve()
    keys = ('thread-project-assignments', 'app-server-project-id-by-legacy-project-id-by-host',
            'projectless-thread-ids')
    settings = {}
    db = home / '.codex-global-state.sqlite'
    if db.is_file():
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True, timeout=5)) as conn:
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE scope = 'global' AND key IN (?, ?, ?)", keys)
            settings = {key: json.loads(value) for key, value in rows}
    if not settings:
        try:
            settings = json.loads((home / '.codex-global-state.json').read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            pass

    return settings


def desktop_project_id(source, settings=None):
    # Translate desktop sidebar assignments into native app-server project IDs.
    if settings is None:
        settings = desktop_project_settings()
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex').resolve()
    thread_id = source['id']
    if thread_id in (settings.get('projectless-thread-ids') or ()):
        return None
    membership = (settings.get('thread-project-assignments') or {}).get(thread_id)
    if not membership:
        return source.get('project_id')
    if membership.get('projectKind') != 'local':
        raise ValueError('无法确认此会话在本机项目中的归属。')
    legacy_id = membership.get('projectId')
    by_host = settings.get('app-server-project-id-by-legacy-project-id-by-host') or {}
    mapping = next((projects for host, projects in by_host.items()
                    if host.startswith('local:') and path_key(host[6:]) == path_key(str(home))), {})
    native_id = mapping.get(legacy_id)
    if native_id:
        return native_id
    # Some versions already store a native ID in the sidebar assignment.
    state = home / 'state_5.sqlite'
    with closing(sqlite3.connect(state.as_uri() + '?mode=ro', uri=True, timeout=5)) as conn:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'projects'").fetchone():
            if conn.execute('SELECT 1 FROM projects WHERE id = ?', (legacy_id,)).fetchone():
                return legacy_id
    raise ValueError('无法确认源会话的项目 ID，请核对侧栏项目归属后再交接')



def handoff_project_confirmed(source, target, cwd, project):
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    db = home / 'state_5.sqlite'
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        conn.row_factory = sqlite3.Row
        rows = {row['id']: dict(row) for row in conn.execute(
            'SELECT id, cwd, project_id, archived FROM threads WHERE id IN (?, ?)', (source, target))}
    original, destination = rows.get(source), rows.get(target)
    if not original or not destination or destination['archived'] or destination['project_id'] != project:
        return False
    if any(path_key(normalize_path(row['cwd'])) != path_key(cwd) for row in (original, destination)):
        return False
    settings = desktop_project_settings()
    assignments = settings.get('thread-project-assignments') or {}
    source_assignment, target_assignment = assignments.get(source), assignments.get(target)
    if source_assignment and target_assignment and (
            source_assignment.get('projectId') != target_assignment.get('projectId')
            or source_assignment.get('projectKind') != target_assignment.get('projectKind')):
        return False
    try:
        return (desktop_project_id(original, settings) == project
                and desktop_project_id(destination, settings) == project)
    except ValueError:
        return False


def sidebar_confirmation(receipt):
    """Return the observed state of a named project's sidebar entry for the Windows overlay."""
    probe = os.environ.get('CODEX_HANDOFF_SIDEBAR_PROBE') if os.name == 'nt' else None
    if not receipt['project'] or not (probe or receipt.get('require_sidebar')):
        return True, None
    db = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'state_5.sqlite'
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        project = conn.execute('SELECT name FROM projects WHERE id = ?', (receipt['project'],)).fetchone()
        if not project:
            return False, None
        title = conn.execute('SELECT name FROM threads WHERE id = ?', (receipt['target'],)).fetchone()
        if not title or not title[0]:
            return False, project[0]
        if conn.execute('SELECT count(*) FROM projects WHERE name = ?', project).fetchone()[0] != 1:
            return False, project[0]
        if conn.execute('SELECT count(*) FROM threads WHERE project_id = ? AND name = ? AND archived = 0',
                        (receipt['project'], title[0])).fetchone()[0] != 1:
            return False, project[0]
    if not probe:
        return False, project[0]
    try:
        result = subprocess.run([probe, '--verify-project-sidebar', project[0], title[0]],
                                timeout=8, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        return result.returncode == 0, project[0]
    except (OSError, subprocess.SubprocessError):
        return False, project[0]


def delivered_to_thread(thread_id, project_id, markdown=None, *, digest=None, cwd=None, completed=False):
    expected = digest if digest is not None else delivery_digest(markdown)
    home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    db = home / 'state_5.sqlite'
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
            row = conn.execute('SELECT rollout_path, project_id, cwd, archived FROM threads WHERE id = ?', (thread_id,)).fetchone()
        if not row or row[3] or (project_id and row[1] != project_id):
            return False
        if cwd is not None and path_key(normalize_path(row[2])) != path_key(cwd):
            return False
        with Path(normalize_path(row[0])).open(encoding='utf-8') as stream:
            # The submitted handoff is the first user prompt of a newly created thread.
            matched = False
            for index, line in enumerate(stream):
                if index >= 128 and not matched:
                    break
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict) or not isinstance(record.get('payload'), dict):
                    continue
                payload = record['payload']
                if matched and record.get('type') == 'event_msg':
                    if payload.get('type') == 'task_complete':
                        return True
                    if payload.get('type') == 'turn_aborted':
                        return False
                item = payload.get('item')
                if (record.get('type') == 'event_msg' and payload.get('type') == 'item_completed'
                        and isinstance(item, dict)
                        and str(item.get('type', '')).replace('_', '').lower() == 'usermessage'):
                    body = content_text(item.get('content') or item.get('message'))
                elif record.get('type') == 'event_msg' and payload.get('type') == 'user_message':
                    body = payload.get('message')
                elif (record.get('type') == 'response_item' and payload.get('type') == 'message'
                      and payload.get('role') == 'user'):
                    body = content_text(payload.get('content'))
                else:
                    continue
                if isinstance(body, str) and delivery_digest(body) == expected:
                    if not completed:
                        return True
                    matched = True
    except (OSError, UnicodeError, sqlite3.Error):
        pass
    return False


def source_turn_running(rollout_path):
    # Read backwards to the latest turn boundary without scanning older turns.
    with Path(normalize_path(rollout_path)).open('rb') as stream:
        offset = stream.seek(0, os.SEEK_END)
        prefix = b''
        while offset:
            start = max(0, offset - 65536)
            stream.seek(start)
            prefix, *lines = (stream.read(offset - start) + prefix).split(b'\n')
            if not start:
                lines.insert(0, prefix)
            offset = start
            for line in reversed(lines):
                if not any(marker in line for marker in (b'task_started', b'task_complete', b'turn_aborted')):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get('type') != 'event_msg':
                    continue
                payload = record.get('payload')
                kind = payload.get('type') if isinstance(payload, dict) else None
                if kind in ('task_started', 'task_complete', 'turn_aborted'):
                    return kind == 'task_started'
    return False


def delivery_receipt_path(source_id):
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    return home / 'session-handoff' / 'deliveries' / (delivery_digest(source_id) + '.json')


@contextmanager
def lock_source_handoff(source_id):
    path = delivery_receipt_path(source_id).with_suffix('.lock')
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as lock:
        try:
            if os.name == 'nt':
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError('这个原会话的交接正在处理中，请稍后再查看。') from error
        yield


def receipt_target_live(target_id, receipt_path):
    if not target_id:
        return True
    db = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'state_5.sqlite'
    if not db.is_file():
        return True
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
            row = conn.execute('SELECT archived FROM threads WHERE id = ?', (target_id,)).fetchone()
        if row is not None:
            return not row[0]
        # Allow a brief window for freshly reserved targets before expiring deleted ones.
        return (time.time() - receipt_path.stat().st_mtime) < 30
    except (OSError, sqlite3.Error):
        return True


def read_delivery_receipt(source):
    path = delivery_receipt_path(source['id'])
    try:
        receipt = json.loads(path.read_text(encoding='utf-8'))
        if (receipt['source'] == source['id'] and receipt['target'] != source['id']
                and path_key(receipt['cwd']) == path_key(source['cwd'])):
            if receipt.get('target') and not receipt_target_live(receipt['target'], path):
                path.unlink(missing_ok=True)
                return None
            return receipt
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RuntimeError('无法核对原会话的交接记录。') from error
    raise RuntimeError('原会话的交接记录与当前工作区不一致。')


def handoff_progress(source_id, *, resume_archive=False):
    home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    db = home / 'state_5.sqlite'
    if not source_id or not db.is_file():
        raise ValueError('未找到原会话的交接状态。')
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
        row = conn.execute('SELECT cwd, archived, name, title FROM threads WHERE id = ?', (source_id,)).fetchone()
    if not row:
        raise ValueError('未找到原会话的交接状态。')
    receipt = read_delivery_receipt({'id': source_id, 'cwd': normalize_path(row[0])})
    if not receipt:
        raise ValueError('交接记录暂未生成。')
    data = {'source_id': source_id, 'source_title': display_title({'id': source_id, 'name': row[2], 'title': row[3]}),
            'title': receipt['title'], 'queued': bool(receipt.get('queued')), 'ready': False, 'archived': bool(row[1])}
    target, digest = receipt['target'], receipt.get('digest')
    if not target:
        return {**data, 'message': '正在核对新会话和投递记录。'}
    data['project_confirmed'] = handoff_project_confirmed(source_id, target, receipt['cwd'], receipt['project'])
    if not data['project_confirmed']:
        return {**data, 'message': '等待确认新会话归到原项目，原会话暂时保留。'}
    data['url'] = f'codex://threads/{target}'
    if not digest:
        return {**data, 'message': '新会话已创建，正在核对投递记录。'}
    scope = {'digest': digest, 'cwd': receipt['cwd']}
    if not delivered_to_thread(target, receipt['project'], **scope):
        return {**data, 'message': '正在等待新会话接收交接文档…'}
    if not delivered_to_thread(target, receipt['project'], completed=True, **scope):
        return {**data, 'message': '新会话首轮正在确认接手，结束后继续核对归档。'}
    data['sidebar_confirmed'], project_name = sidebar_confirmation(receipt)
    sidebar_elapsed = (receipt.get('completed_at') is not None
                       and (time.time() - receipt['completed_at']) >= SIDEBAR_GRACE_SECONDS)
    if not data['sidebar_confirmed'] and not sidebar_elapsed:
        group = f'「{project_name}」' if project_name else '原项目'
        return {**data, 'message': f'正在等新会话出现在侧栏。可展开{group}查看。'}
    if not row[1] and receipt.get('archive_state') == 'deferred_writer_lock':
        return {**data, 'ready': True, 'archive_deferred': True,
                'message': '新会话已就绪。旧会话正被 Codex 主窗口占用，可在左侧栏手动归档（锁释放后也会自动清理）。'}
    if not row[1]:
        if resume_archive and (receipt.get('require_sidebar') or sidebar_elapsed):
            archive_after_delivery(source_id, target, receipt['project'], receipt['cwd'], digest, wait=False)
        return {**data, 'message': '新会话已接手，正在等待原会话归档…'}
    return {**data, 'ready': True, 'message': '交接已完成，旧会话已归档。'}


def save_delivery_receipt(receipt):
    path = delivery_receipt_path(receipt['source'])
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_text(json.dumps(receipt, ensure_ascii=False), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def latest_handoff_progress():
    directory = delivery_receipt_path('').parent
    entries = sorted(directory.glob('*.json'), key=lambda path: path.stat().st_mtime_ns, reverse=True)
    for entry in entries:
        try:
            receipt = json.loads(entry.read_text(encoding='utf-8'))
            return handoff_progress(receipt['source'])
        except (OSError, ValueError, RuntimeError, KeyError, sqlite3.Error):
            continue
    return None


def matching_queue_item(server, target, digest):
    items = server.send('thread/queue/list', {'threadId': target}).get('data', [])
    if len(items) == 1 and delivery_digest(content_text(items[0].get('input'))) == digest:
        return items[0]['id']
    return None


def resume_queued_delivery(target, project, cwd, digest):
    server = AppServer(locate_codex())
    try:
        server.send('initialize', {'clientInfo': {'name': 'session-handoff', 'version': '1.2.6'},
                                   'capabilities': {'experimentalApi': True}})
        server.send('initialized', {}, notification=True)
        params = {'threadId': target}
        queued_id = matching_queue_item(server, target, digest)
        if not queued_id:
            return
        thread = server.send('thread/resume', params).get('thread', {})
        if ((project and thread.get('projectId') != project)
                or path_key(normalize_path(thread.get('cwd'))) != path_key(cwd)):
            return
        if delivered_to_thread(target, project, digest=digest, cwd=cwd):
            return
        try:
            server.send('thread/queue/start', {**params, 'queuedSubmissionId': queued_id})
        except RuntimeError:
            # A start can consume the item before returning an error. Keep this connection alive.
            if server.send('thread/queue/list', params).get('data'):
                return
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            try:
                event = server.responses.get(timeout=2)
            except queue.Empty:
                continue
            if event is None or (event.get('method') == 'turn/completed' and event.get('params', {}).get('threadId') == target):
                return
    finally:
        server.close()


def wait_turn_completed(server, thread_id, timeout=90):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            event = server.responses.get(timeout=min(2, max(0.1, deadline - time.monotonic())))
        except queue.Empty:
            continue
        if event is None:
            return False
        if 'id' in event and 'method' in event:
            try:
                server.reply_error(event['id'], 'Turn 1 handoff ack does not run tools')
            except OSError:
                return False
            continue
        if event.get('method') == 'turn/completed':
            params = event.get('params') or {}
            if not params.get('threadId') or params.get('threadId') == thread_id:
                return True
    return False


def finish_queued_handoff(source, target, project, cwd, digest, archive):
    time.sleep(2)
    if not delivered_to_thread(target, project, digest=digest, cwd=cwd):
        try:
            resume_queued_delivery(target, project, cwd, digest)
        except (OSError, RuntimeError, ValueError, queue.Empty, subprocess.SubprocessError):
            pass
    if archive:
        return archive_after_delivery(source, target, project, cwd, digest)
    return delivered_to_thread(target, project, digest=digest, cwd=cwd)


def is_active_writer_error(error):
    return 'already has an active writer' in str(error).lower()


def ui_archive_source(source_id, project_id, *, allow_hover=True):
    """Trigger Codex Desktop's native sidebar archive button when the source is writer-locked."""
    probe = os.environ.get('CODEX_HANDOFF_SIDEBAR_PROBE') if os.name == 'nt' else None
    if not probe or not source_id or not project_id:
        return False
    db = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex') / 'state_5.sqlite'
    if not db.is_file():
        return False
    try:
        with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
            conn.row_factory = sqlite3.Row
            project = conn.execute('SELECT name FROM projects WHERE id = ?', (project_id,)).fetchone()
            if not project or not project['name']:
                return False
            project_name = project['name']
            if conn.execute('SELECT count(*) FROM projects WHERE name = ?', (project_name,)).fetchone()[0] != 1:
                return False
            src = conn.execute('SELECT id, name, title, project_id, archived FROM threads WHERE id = ?', (source_id,)).fetchone()
            if not src or src['archived']:
                return bool(src and src['archived'])
            source_title = display_title(dict(src))
            unarchived = [dict(row) for row in conn.execute(
                'SELECT id, name, title, project_id FROM threads WHERE archived = 0')]
        settings = desktop_project_settings()
        matching_ids = []
        for row in unarchived:
            if display_title(row) != source_title:
                continue
            try:
                if desktop_project_id(row, settings) == project_id:
                    matching_ids.append(row['id'])
            except ValueError:
                continue
        if matching_ids != [source_id]:
            return False
        flag = '--archive-project-chat' if allow_hover else '--archive-project-chat-silent'
        result = subprocess.run([probe, flag, project_name, source_title],
                                timeout=10, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode != 0:
            return False
        for _ in range(15):
            time.sleep(0.2)
            with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
                archived = conn.execute('SELECT archived FROM threads WHERE id = ?', (source_id,)).fetchone()
            if archived and archived[0]:
                return True
    except (OSError, subprocess.SubprocessError, sqlite3.Error, ValueError):
        return False
    return False


def mark_receipt_archive_state(source, cwd, state):
    try:
        receipt = read_delivery_receipt({'id': source, 'cwd': cwd})
        if receipt and receipt.get('source') and receipt.get('archive_state') != state:
            receipt['archive_state'] = state
            save_delivery_receipt(receipt)
    except (OSError, RuntimeError, ValueError, KeyError):
        pass


def archive_after_delivery(source, target, project, cwd, digest, *, wait=True):
    if not source or not target or source.lower() == target.lower():
        return False
    receipt = read_delivery_receipt({'id': source, 'cwd': cwd})
    if receipt and receipt.get('task_id') and not handoff_store().path(receipt['task_id']).is_file():
        return False
    db = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'state_5.sqlite'
    deadline = time.monotonic() + 600
    confirmed_since = None
    writer_lock_hits = 0
    first_check = True
    while first_check or (wait and time.monotonic() < deadline):
        first_check = False
        if wait:
            time.sleep(2)
        if not db.is_file():
            return False
        try:
            with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
                row = conn.execute('SELECT rollout_path, archived, cwd FROM threads WHERE id = ?', (source,)).fetchone()
            if not row or path_key(normalize_path(row[2])) != path_key(cwd):
                return False
            if row[1]:
                mark_receipt_archive_state(source, cwd, 'archived')
                return True
            if (not handoff_project_confirmed(source, target, cwd, project)
                    or not delivered_to_thread(target, project, digest=digest, cwd=cwd, completed=True)
                    or source_turn_running(row[0])):
                continue
            if confirmed_since is None:
                confirmed_since = time.monotonic()
            sidebar_elapsed = (
                (wait and (time.monotonic() - confirmed_since) >= SIDEBAR_GRACE_SECONDS)
                or (receipt and receipt.get('completed_at') is not None
                    and (time.time() - receipt['completed_at']) >= SIDEBAR_GRACE_SECONDS)
            )
            if receipt and not sidebar_elapsed and not sidebar_confirmation(receipt)[0]:
                continue
            server = AppServer(locate_codex())
            try:
                server.send('initialize', {'clientInfo': {'name': 'session-handoff', 'version': '1.3.7'}})
                server.send('initialized', {}, notification=True)
                server.send('thread/archive', {'threadId': source})
                mark_receipt_archive_state(source, cwd, 'archived')
                return True
            except RuntimeError as error:
                if is_active_writer_error(error):
                    if ui_archive_source(source, project, allow_hover=wait):
                        mark_receipt_archive_state(source, cwd, 'archived')
                        return True
                    writer_lock_hits += 1
                    if not wait or writer_lock_hits >= 2:
                        mark_receipt_archive_state(source, cwd, 'deferred_writer_lock')
                        return False
                    continue
                raise
            finally:
                server.close()
        except (OSError, RuntimeError, ValueError, sqlite3.Error, queue.Empty, subprocess.SubprocessError):
            continue
    return False


def sweep_deferred_archives():
    """Retry archiving previously writer-locked source threads once Codex Desktop releases them."""
    directory = delivery_receipt_path('').parent
    if not directory.is_dir():
        return {'archived': [], 'deferred': []}
    db = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'state_5.sqlite'
    if not db.is_file():
        return {'archived': [], 'deferred': []}
    candidates = []
    for entry in sorted(directory.glob('*.json'), key=lambda path: path.stat().st_mtime_ns, reverse=True):
        try:
            receipt = json.loads(entry.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if receipt.get('archive_state') != 'deferred_writer_lock':
            continue
        source, target, cwd = receipt.get('source'), receipt.get('target'), receipt.get('cwd')
        if not source or not target or not cwd:
            continue
        try:
            with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=1)) as conn:
                row = conn.execute('SELECT rollout_path, archived, cwd FROM threads WHERE id = ?', (source,)).fetchone()
        except sqlite3.Error:
            continue
        if not row or row[1]:
            receipt['archive_state'] = 'archived'
            try:
                save_delivery_receipt(receipt)
            except OSError:
                pass
            continue
        if (path_key(normalize_path(row[2])) != path_key(cwd)
                or not handoff_project_confirmed(source, target, cwd, receipt.get('project'))
                or not delivered_to_thread(target, receipt.get('project'), digest=receipt.get('digest'), cwd=cwd, completed=True)
                or source_turn_running(row[0])):
            continue
        candidates.append(receipt)
    if not candidates:
        return {'archived': [], 'deferred': []}
    archived, deferred = [], []
    server = AppServer(locate_codex())
    try:
        server.send('initialize', {'clientInfo': {'name': 'session-handoff', 'version': '1.3.7'}})
        server.send('initialized', {}, notification=True)
        for receipt in candidates:
            source = receipt['source']
            try:
                server.send('thread/archive', {'threadId': source})
                receipt['archive_state'] = 'archived'
                save_delivery_receipt(receipt)
                archived.append(source)
            except (RuntimeError, OSError, queue.Empty) as error:
                if is_active_writer_error(error) and ui_archive_source(source, receipt.get('project'), allow_hover=False):
                    receipt['archive_state'] = 'archived'
                    try:
                        save_delivery_receipt(receipt)
                    except OSError:
                        pass
                    archived.append(source)
                else:
                    deferred.append(source)
    except (OSError, RuntimeError, queue.Empty):
        deferred.extend(item['source'] for item in candidates if item['source'] not in archived and item['source'] not in deferred)
    finally:
        server.close()
    return {'archived': archived, 'deferred': deferred}


def start_delivery_worker(command, source, target, project, cwd, digest):
    options = {'creationflags': subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
    try:
        subprocess.Popen([sys.executable, '-B', '-X', 'utf8', str(Path(__file__).resolve()),
                          command, source, target, project or '', cwd, digest],
                         cwd=Path(sys.executable).parent, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options)
    except OSError:
        return False
    return True


def schedule_archive(source, target, project, cwd, digest, *, resume=False):
    worker = '--deliver-and-archive' if resume else '--archive-after-delivery'
    if start_delivery_worker(worker, source, target, project, cwd, digest):
        return '新会话完成首轮且原会话当前回合结束后，将自动归档原会话。'
    return '归档未启动，可在确认送达后从侧栏归档原会话。'


def continue_delivery(receipt, output):
    source, target, project, cwd, digest = (receipt[key] for key in ('source', 'target', 'project', 'cwd', 'digest'))
    output['delivery_confirmed'] = delivered_to_thread(target, project, digest=digest, cwd=cwd)
    output['archive_message'] = schedule_archive(source, target, project, cwd, digest, resume=True)
    return output


def reuse_delivery(receipt):
    target, cwd = receipt['target'], receipt['cwd']
    if not target:
        raise RuntimeError('上一次创建结果尚未确认，请先在侧栏查找「' + receipt['title'] + '」。')
    output = {'threadId': target, 'title': receipt['title'], 'cwd': cwd, 'projectId': receipt['project'],
              'url': f'codex://threads/{target}', 'queued': False, 'delivery_confirmed': False}
    if receipt.get('task_id'):
        path = handoff_store().path(receipt['task_id'])
        output.update(task_id=receipt['task_id'], handoff_path=str(path))
        if receipt.get('digest') and not path.is_file():
            return {**output, 'error': '未找到该任务的 handoff.md。请恢复文件后继续交接。'}
    digest = receipt.get('digest')
    if not digest:
        return {**output, 'error': '已保留之前创建的新会话，请打开它检查配置后继续。'}
    queued = receipt.get('queued', True)
    if not queued and not delivered_to_thread(target, receipt['project'], digest=digest, cwd=cwd):
        try:
            server = AppServer(locate_codex())
            try:
                server.send('initialize', {'clientInfo': {'name': 'session-handoff', 'version': '1.2.6'},
                                           'capabilities': {'experimentalApi': True}})
                server.send('initialized', {}, notification=True)
                queued = bool(matching_queue_item(server, target, digest))
            finally:
                server.close()
        except (OSError, RuntimeError, ValueError, queue.Empty):
            pass
        if not queued and not delivered_to_thread(target, receipt['project'], digest=digest, cwd=cwd):
            return {**output, 'error': '已保留之前创建的新会话，投递仍未确认。请打开该会话检查后续办。'}
    output['queued'] = True
    return continue_delivery(receipt, output)


def execute(arguments, data):
    with lock_source_handoff(data['current']['id']):
        return execute_locked(arguments, data)


def execute_locked(arguments, data):
    source = data['current']
    if not source['cwd']:
        raise ValueError('源线程缺少工作目录')
    receipt = read_delivery_receipt(source)
    if receipt:
        return reuse_delivery(receipt)
    if not arguments.get('handoff_markdown') and 'handoff_markdown' not in data:
        data = preview(arguments, {}, data)
    title = (arguments.get('target_title') or data['next_title']).strip()
    if not title:
        raise ValueError('新会话标题不能为空')
    markdown = arguments.get('handoff_markdown') or data['handoff_markdown']
    if arguments.get('handoff_markdown') and arguments.get('custom_note') and arguments['custom_note'] not in markdown:
        markdown += '\n用户补充备注：' + arguments['custom_note']
    markdown, count = prepare_delivery(markdown, title, limit=False)
    store = handoff_store()
    task_id = store.resolve(source['id'])
    project_id = desktop_project_id(source)
    handoff_path = store.path(task_id)
    handoff_created = not handoff_path.is_file()
    try:
        # Save the source's state before starting the target, even when the source has never handed off.
        saved = store.save(task_id, source['id'], title, markdown, workspace=source['cwd'],
                           source_title=source['display_title'], endpoint='Codex Desktop')
    except OSError:
        return {'error': '无法保存 handoff.md，未创建新会话。', 'task_id': task_id, 'handoff_path': str(handoff_path),
                'queued': False, 'delivery_confirmed': False}
    prompt = saved['handoff_prompt']
    executable = locate_codex()
    server = AppServer(executable)
    new_id = None
    thread = {}
    turn_completed = False
    early_error = None
    try:
        server.send('initialize', {'clientInfo': {'name': source.get('originator') or 'Codex Desktop', 'version': '1.0.0'},
                                   'capabilities': {'experimentalApi': True}})
        server.send('initialized', {}, notification=True)
        start_params = {'cwd': source['cwd'], 'approvalPolicy': source.get('approval_mode') or 'on-request',
                        'sandbox': 'workspace-write', 'model': HANDOFF_MODEL,
                        'config': {'model_reasoning_effort': HANDOFF_EFFORT}}
        if project_id:
            start_params['projectId'] = project_id
        receipt = dict(source=source['id'], target=None, project=project_id, cwd=source['cwd'], title=title,
                       queued=False, task_id=task_id)
        if project_id and os.environ.get('CODEX_HANDOFF_SIDEBAR_PROBE'):
            receipt['require_sidebar'] = True
        save_delivery_receipt(receipt)
        started = server.send('thread/start', start_params)
        thread = started.get('thread') or {}
        new_id = thread.get('id') or started.get('threadId') or started.get('id')
        if not new_id:
            raise RuntimeError('thread/start 未返回线程 ID')
        receipt['target'] = new_id
        save_delivery_receipt(receipt)
        server.send('thread/name/set', {'threadId': new_id, 'name': title})
        # Persist the thread's default settings before completing Turn 1.
        server.send('thread/settings/update', {'threadId': new_id, 'model': HANDOFF_MODEL, 'effort': HANDOFF_EFFORT})
        if project_id and thread.get('projectId') != project_id:
            early_error = '线程已创建，项目归属未确认。请移动这个线程后继续。'
        if early_error is None:
            try:
                store.bind(new_id, task_id)
                receipt['digest'] = delivery_digest(prompt)
                save_delivery_receipt(receipt)
            except OSError:
                early_error = '线程已创建，保存投递记录失败。请打开该会话检查后续办。'
        if early_error is None:
            try:
                # Complete the zero-tool Turn 1 on this same AppServer and close it
                # so the thread writer lock is 100% released before Codex Desktop opens V1.
                server.send('turn/start', {
                    'threadId': new_id,
                    'input': [{'type': 'text', 'text': prompt}],
                    'effort': 'low',
                })
                turn_completed = wait_turn_completed(server, new_id)
            except (OSError, RuntimeError, ValueError, queue.Empty):
                turn_completed = False
    except Exception as exc:
        raise RuntimeError('创建或配置线程失败' + (f'，已创建线程 {new_id}，请核查后继续' if new_id else '')) from exc
    finally:
        server.close()
    output = {'threadId': new_id, 'title': title, 'cwd': source['cwd'], 'url': f'codex://threads/{new_id}',
              'redacted_count': count + saved['redacted_count'] + (data['redacted_count'] if not arguments.get('handoff_markdown') else 0),
              'task_id': task_id, 'handoff_path': str(handoff_path), 'handoff_created': handoff_created,
              'queued': False, 'delivery_confirmed': False}
    if project_id and not (early_error and '项目归属' in early_error):
        output['projectId'] = project_id
    if early_error:
        return {**output, 'error': early_error}
    if turn_completed:
        output['queued'] = receipt['queued'] = True
        output['delivery_confirmed'] = True
        output['turn_completed'] = True
        receipt['completed_at'] = time.time()
        try:
            save_delivery_receipt(receipt)
        except OSError:
            output['warning'] = '交接已完成，本机未能更新投递记录。请用此链接续办。'
        output['archive_message'] = schedule_archive(source['id'], new_id, project_id, source['cwd'], receipt['digest'], resume=False)
        return output
    if delivered_to_thread(new_id, project_id, digest=receipt['digest'], cwd=source['cwd']):
        output['queued'] = receipt['queued'] = True
        output['delivery_confirmed'] = True
        try:
            save_delivery_receipt(receipt)
        except OSError:
            pass
        output['archive_message'] = schedule_archive(source['id'], new_id, project_id, source['cwd'], receipt['digest'], resume=False)
        return output
    try:
        subprocess.run(cli_command(executable) + ['queue', '--thread', new_id, '--message', prompt, '--resume'],
                       timeout=30, check=True, capture_output=True, encoding='utf-8')
    except (OSError, subprocess.SubprocessError):
        return {**output, **reuse_delivery(receipt)}
    output['queued'] = receipt['queued'] = True
    try:
        save_delivery_receipt(receipt)
    except OSError:
        output['warning'] = '交接已入队，本机未能更新投递记录。请用此链接续办。'
    return continue_delivery(receipt, output)


def handle(name, arguments, meta):
    try:
        if name not in ('open_handoff_panel', 'handoff_status', 'handoff_defer', 'handoff_preview', 'handoff_execute', 'handoff_progress'):
            raise ValueError('未知工具')
        lightweight = name in ('open_handoff_panel', 'handoff_status', 'handoff_defer')
        if name in ('handoff_execute', 'handoff_defer') and not (
                arguments.get('thread_id') or meta.get('threadId') or meta.get('thread_id')):
            raise ValueError('请先选择要交接的源会话。')
        data = (handoff_progress(arguments.get('thread_id')) if name == 'handoff_progress'
                else source_status(arguments, meta, notify=lightweight, defer=name == 'handoff_defer'))
        if name == 'handoff_preview':
            data = preview(arguments, meta, data)
        if name == 'handoff_execute':
            data = execute(arguments, data)
        error = bool(data.get('error'))
    except Exception as exc:
        print(type(exc).__name__, file=sys.stderr)
        message = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else '读取 Codex 状态或调用 CLI 失败，请检查本地环境。'
        data, error = {'error': redact_secrets(message)[0]}, True
    return {'content': [{'type': 'text', 'text': json.dumps(data, ensure_ascii=False)}], 'structuredContent': data, 'isError': error}


TOOLS = []
for name, description in [('open_handoff_panel', '打开 Codex 会话交接面板'), ('handoff_status', '刷新会话健康状态'), ('handoff_defer', '设置或取消待交接标记'), ('handoff_preview', '生成六章节交接预览'), ('handoff_execute', '同项目创建新会话并入队交接文档'), ('handoff_progress', '核对交接完成状态')]:
    properties = {'thread_id': {'type': 'string'}, 'max_turns': {'type': 'integer', 'minimum': 6, 'maximum': 10, 'default': 8}, 'custom_note': {'type': 'string'}}
    properties.update(trigger_type={'type': 'string'}, excluded_attempts={'type': 'string'}, target_title={'type': 'string'})
    metadata = {'ui': {'visibility': ['app'] if name in ('handoff_status', 'handoff_defer', 'handoff_progress') else ['app', 'model']}}
    if name == 'open_handoff_panel':
        metadata['ui']['resourceUri'] = URI
        metadata['openai/ui'] = {'entrypoints': [{'type': 'thread'}]}
    if name == 'handoff_execute':
        properties.update(target_title={'type': 'string'}, handoff_markdown={'type': 'string'})
    if name == 'handoff_defer':
        properties['enabled'] = {'type': 'boolean', 'default': True}
    TOOLS.append({'name': name, 'description': description, 'inputSchema': {'type': 'object', 'properties': properties, 'additionalProperties': False}, '_meta': metadata})
    if name not in ('handoff_execute', 'handoff_defer'):
        TOOLS[-1]['annotations'] = {'readOnlyHint': True, 'openWorldHint': False}
    if name == 'open_handoff_panel':
        TOOLS[-1]['title'] = '会话交接'
RESOURCE = {'uri': URI, 'name': '会话交接', 'mimeType': 'text/html;profile=mcp-app', '_meta': {'ui': {'prefersBorder': False}}}


def read_resource(uri):
    if uri != URI:
        raise ValueError('未知资源')
    return {'contents': [{**RESOURCE, 'text': (BIN.parent / 'ui/panel.html').read_text(encoding='utf-8')}]}


if __name__ == '__main__':
    if sys.argv[1:2] == ['--deliver-and-archive']:
        sys.exit(0 if finish_queued_handoff(*sys.argv[2:], archive=sys.argv[1] == '--deliver-and-archive') else 1)
    if sys.argv[1:2] == ['--archive-after-delivery']:
        sys.exit(0 if archive_after_delivery(*sys.argv[2:]) else 1)
    StdioServer(TOOLS, handle, [RESOURCE], read_resource, server_name='codex-handoff').run()
