"""Codex plugin tests use temporary SQLite, rollouts and a CLI stub only."""
import importlib.util
import json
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
import unittest
from unittest.mock import patch
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'codex-handoff/plugins/codex-handoff'
SPEC = importlib.util.spec_from_file_location('codex_handoff', PLUGIN / 'bin/server.py')
codex = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(codex)

STUB = r'''
import json, os, sys, time
from pathlib import Path
trace = Path(os.environ['STUB_TRACE'])
def log(value):
    with trace.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(value) + '\n')
if sys.argv[1] == 'queue':
    log({'queue': sys.argv[2:]})
    sys.exit(int(os.environ.get('STUB_QUEUE_FAIL', '0')))
for line in sys.stdin:
    request = json.loads(line)
    log(request)
    if 'id' not in request:
        continue
    result = {}
    if request['method'] == 'thread/start':
        expected_handoff = os.environ.get('STUB_EXPECT_HANDOFF')
        if expected_handoff and os.environ.get('STUB_EXPECT_HANDOFF_TEXT', '## 1. ') not in Path(expected_handoff).read_text(encoding='utf-8'):
            sys.exit(93)
        gate = os.environ.get('STUB_START_GATE')
        if gate:
            for _ in range(240):
                if Path(gate).is_file():
                    break
                time.sleep(.05)
        thread = {'id': os.environ.get('STUB_NEW_THREAD', 'new-thread')}
        if not os.environ.get('STUB_IGNORE_PROJECT'):
            thread['projectId'] = request['params'].get('projectId')
        result = {'thread': thread}
    elif request['method'] == 'thread/metadata/update' and os.environ.get('STUB_ASSIGN_PROJECT'):
        result = {'thread': {'id': request['params']['threadId'], 'projectId': request['params']['projectId']}}
    elif request['method'] == 'turn/start':
        if os.environ.get('STUB_TURN_FAIL'):
            print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'error': {'code': -32601, 'message': 'unsupported'}}), flush=True)
            continue
        result = {'turn': {'id': 'turn-1'}}
        print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
        gate = os.environ.get('STUB_TURN_GATE')
        if gate:
            for _ in range(240):
                if Path(gate).is_file():
                    break
                time.sleep(.05)
        print(json.dumps({'jsonrpc': '2.0', 'method': 'turn/completed', 'params': {'threadId': request['params']['threadId'],
                  'turn': {'id': 'turn-1', 'status': os.environ.get('STUB_TURN_STATUS', 'completed')}}}), flush=True)
        continue
    elif request['method'] == 'thread/queue/list' and os.environ.get('STUB_RETAIN_ON_ERROR'):
        queued = [json.loads(row)['queue'] for row in trace.read_text(encoding='utf-8').splitlines() if '"queue":' in row]
        result = {'data': [{'id': 'existing-item', 'input': [{'type': 'text', 'text': queued[-1][3]}]}]} if queued else {'data': []}
    print(json.dumps({'jsonrpc': '2.0', 'method': 'test/notification'}), flush=True)
    print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}), flush=True)
'''


class CodexTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.rollout = self.directory / 'rollout-test.jsonl'
        records = [{'type': 'compacted', 'payload': {'message': '压缩里程碑'}}]
        for index in range(12):
            text = f'需求 {index}'
            if index == 11:
                text += '\n<CONTEXT_SUMMARY>最新摘要</CONTEXT_SUMMARY>\n<environment_context>隐藏环境</environment_context>\n# AGENTS.md instructions\n<INSTRUCTIONS>隐藏指令</INSTRUCTIONS>\n<permissions instructions>隐藏权限</permissions instructions>'
            for kind, payload in [('event_msg', {'type': 'user_message', 'message': text}),
                                   ('response_item', {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}),
                                   ('event_msg', {'type': 'agent_message', 'message': f'结论 {index} password=private-value'}),
                                   ('response_item', {'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': f'结论 {index} password=private-value'}]})]:
                records.append({'type': kind, 'payload': payload})
        records += [{'type': 'event_msg', 'payload': {'type': 'context_compacted'}},
                    {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'last_token_usage': {'input_tokens': 72700}, 'model_context_window': 475000}}}]
        self.rollout.write_text('\n'.join(json.dumps(row) for row in records) + '\n', encoding='utf-8')
        self.db = self.directory / 'state_5.sqlite'
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute('CREATE TABLE threads (id TEXT, name TEXT, title TEXT, cwd TEXT, rollout_path TEXT, project_id TEXT, source TEXT, originator TEXT, approval_mode TEXT, archived INTEGER, thread_source TEXT, updated_at INTEGER)')
            def insert(id, name='', title='', cwd=r'\\?\C:\Project', archived=0, source='vscode', thread_source='', updated=1, project='project'):
                connection.execute('INSERT INTO threads VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', (id, name, title, cwd, str(self.rollout), project, source, 'Codex Desktop', 'on-request', archived, thread_source, updated))
            insert('source', '项目 V1', '首行\n第二行', updated=10)
            insert('sibling', '', '项目 V3\n第二行', cwd=r'C:\project', project='')
            insert('archived', '项目 V8', archived=1)
            insert('child', '项目 V9', source='{"subagent":{"parent":"source"}}')
            insert('review', '项目 V10', thread_source='guardian_review')
            insert('elsewhere', '', '', cwd=r'C:\Elsewhere', project='other')
        self.stub = self.directory / 'codex_stub.py'
        self.stub.write_text(STUB, encoding='utf-8')
        self.trace = self.directory / 'trace.jsonl'
        self.environment = dict(os.environ, CODEX_HOME=str(self.directory), CODEX_CLI_PATH=str(self.stub), STUB_TRACE=str(self.trace), LOCALAPPDATA=str(self.directory))

    def mcp(self, methods, env=None, *, command=None, cwd=None):
        requests = [{'jsonrpc': '2.0', 'id': index, 'method': method, 'params': params}
                    for index, (method, params) in enumerate(methods)]
        if command is None:
            command = [sys.executable, '-B', '-X', 'utf8', str(PLUGIN / 'bin/server.py')]
        process = subprocess.run(command,
            input=''.join(json.dumps(request) + '\n' for request in requests),
            capture_output=True, encoding='utf-8', env=env or self.environment, timeout=40, cwd=cwd or self.directory)
        self.assertEqual(process.returncode, 0, process.stderr)
        replies = [json.loads(line) for line in process.stdout.splitlines()]
        self.assertEqual(len(replies), len(requests))
        self.assertTrue(all('result' in reply for reply in replies), replies)
        return [reply['result'] for reply in sorted(replies, key=lambda reply: reply['id'])]

    def pipe(self, command, env, *gates):
        process = subprocess.Popen([sys.executable, '-B', '-X', 'utf8', *map(str, command)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, encoding='utf-8', env=env, cwd=self.directory)

        def close():
            for gate in gates:
                gate.touch()
            process.stdin.close()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            for reader in readers:
                reader.join(timeout=2)
            process.stdout.close()
            process.stderr.close()

        def read(stream, frames):
            for line in stream:
                frames.put(line)
            frames.put(None)

        outputs = (queue.Queue(), queue.Queue())
        readers = [threading.Thread(target=read, args=(stream, frames), daemon=True)
                   for stream, frames in zip((process.stdout, process.stderr), outputs)]
        for reader in readers:
            reader.start()
        self.addCleanup(close)
        return process, *outputs

    def test_execute_progress_is_read_during_stdio_execution_and_eof_drains(self):
        create_gate = self.directory / 'create-ready'
        turn_gate = self.directory / 'turn-ready'
        env = {**self.environment, 'STUB_START_GATE': str(create_gate), 'STUB_TURN_GATE': str(turn_gate)}
        process, stdout, _ = self.pipe([PLUGIN / 'bin/server.py'], env, create_gate, turn_gate)

        def send(request_id, name, **arguments):
            request = {'jsonrpc': '2.0', 'id': request_id, 'method': 'tools/call',
                       'params': {'name': name, 'arguments': arguments}}
            process.stdin.write(json.dumps(request) + '\n')
            process.stdin.flush()

        def read():
            return json.loads(stdout.get(timeout=6))

        def progress_until(stage, first_id):
            for request_id in range(first_id, first_id + 80):
                send(request_id, 'handoff_progress', thread_id='source')
                response = read()
                self.assertEqual(response['id'], request_id)
                data = response['result']['structuredContent']
                if data.get('stage') == stage:
                    return data
                time.sleep(.03)
            self.fail(f'No live {stage} progress')

        send(1, 'handoff_execute', thread_id='source', target_title='合成目标')
        send(2, 'handoff_status', thread_id='source')
        creating = progress_until('create', 100)
        self.assertEqual((creating['status'], creating['title']), ('running', '合成目标'))
        self.assertTrue(creating['in_flight'])
        self.assertFalse(creating['ready'])
        self.assertFalse({'url', 'needs_retry'} & creating.keys())
        send(3, 'handoff_progress', thread_id='sibling')
        other = read()
        self.assertEqual(other['id'], 3)
        self.assertTrue(other['result']['isError'])
        self.assertNotIn('in_flight', other['result']['structuredContent'])
        create_gate.touch()
        confirming = progress_until('confirm', 200)
        self.assertEqual(confirming['status'], 'waiting')
        self.assertEqual(confirming['started_at'], creating['started_at'])
        process.stdin.close()
        with self.assertRaises(queue.Empty):
            stdout.get(timeout=.2)
        turn_gate.touch()
        response = read()
        self.assertEqual(response['id'], 1)
        outcome = response['result']['structuredContent']
        self.assertEqual((outcome['stage'], outcome['status']), ('verify', 'waiting'))
        self.assertTrue(outcome['turn_completed'])
        self.assertEqual(read()['id'], 2)
        self.assertIsNone(stdout.get(timeout=6))
        self.assertEqual(process.wait(timeout=5), 0)

    def test_native_progress_events_reach_stderr_before_the_only_stdout_result(self):
        gate = self.directory / 'turn-ready'
        env = {**self.environment, 'STUB_TURN_GATE': str(gate)}
        process, stdout, stderr = self.pipe([ROOT / 'overlay/bridge.py', 'execute', '--host', 'codex',
                                             '--id', 'source', '--target-title', 'PRIVATE_FIXTURE_TITLE',
                                             '--progress-events'], env, gate)
        prefix = 'HANDOFF_PROGRESS '

        def event():
            line = stderr.get(timeout=6)
            self.assertIsNotNone(line)
            self.assertTrue(line.startswith(prefix))
            self.assertTrue(line.isascii())
            self.assertNotIn('PRIVATE_FIXTURE_TITLE', line)
            self.assertNotIn('new-thread', line)
            phase = json.loads(line[len(prefix):])
            self.assertEqual(phase.keys(), {'stage', 'status', 'message'})
            return phase['stage'], phase['status']

        self.assertEqual([event() for _ in range(5)], [
            ('prepare', 'running'), ('create', 'running'), ('configure', 'running'),
            ('send', 'running'), ('confirm', 'waiting')])
        with self.assertRaises(queue.Empty):
            stdout.get(timeout=1)
        self.assertIsNone(process.poll())
        gate.touch()
        self.assertEqual(event(), ('verify', 'running'))
        outcome = json.loads(stdout.get(timeout=6))
        self.assertEqual((outcome['stage'], outcome['status']), ('verify', 'waiting'))
        self.assertTrue(outcome['turn_completed'])
        self.assertIsNone(stdout.get(timeout=6))
        self.assertEqual(process.wait(timeout=5), 0)

        plain = subprocess.run([sys.executable, '-B', str(ROOT / 'overlay/bridge.py'), 'execute',
                                '--host', 'codex', '--id', 'source', '--retry-only'],
                               capture_output=True, encoding='utf-8', timeout=10, env=env, cwd=self.directory)
        self.assertNotIn(prefix, plain.stderr)
        self.assertEqual(len(plain.stdout.splitlines()), 1)

    def save_archive_receipt(self, **overrides):
        store = codex.handoff_store()
        task_id = store.resolve('source')
        handoff = store.path(task_id)
        handoff.parent.mkdir(parents=True, exist_ok=True)
        handoff.write_text('任务接手状态\n', encoding='utf-8')
        receipt = {'source': 'source', 'target': 'sibling', 'project': 'project',
                   'cwd': r'C:\Project', 'title': '项目 V4', 'task_id': task_id,
                   'queued': True, 'digest': 'digest', 'archive_state': 'pending', **overrides}
        codex.save_delivery_receipt(receipt)
        return receipt

    def record_archive(self, method, params, **kwargs):
        if method == 'thread/archive':
            with closing(sqlite3.connect(self.db)) as connection, connection:
                connection.execute('UPDATE threads SET archived=1 WHERE id=?', (params['threadId'],))
        return {}

    def test_explicit_source_identity_and_token_guard(self):
        with patch.dict(os.environ, self.environment):
            data = codex.source_status({}, {})
            self.assertFalse(data['source_confirmed'])
            result = codex.handle('handoff_execute', {}, {})
            self.assertTrue(result['isError'])
            self.assertTrue(codex.handle('handoff_preview', {}, {})['isError'])
            self.assertTrue(codex.handle('handoff_defer', {}, {})['isError'])
            options = {'thread_id': 'source', 'source_token': data['current']['source_token']}
            self.assertTrue(codex.source_status(options, {})['source_confirmed'])
            self.assertTrue(codex.handle('handoff_execute', {**options, 'retry_only': True}, {})['isError'])
            with closing(sqlite3.connect(self.db)) as con, con:
                con.execute("UPDATE threads SET project_id='changed' WHERE id='source'")
            self.assertTrue(codex.handle('handoff_execute', options, {})['isError'])
            self.assertFalse(self.trace.exists())

    def test_project_inferred_only_from_unique_root_never_skip_sidebar(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE project_roots (project_id, path)")
            db.execute("INSERT INTO project_roots VALUES ('mapped',?)", (r'C:\Project',))
        source = {'id': 'unassigned', 'cwd': r'C:\Project', 'project_id': None}
        with patch.dict(os.environ, self.environment):
            self.assertEqual(codex.desktop_project_id(source, {}), 'mapped')
            self.assertIsNone(codex.desktop_project_id(source, {'projectless-thread-ids': ['unassigned']}))
            with patch.object(codex, 'sidebar_probe', return_value=None):
                self.assertFalse(codex.sidebar_confirmation({'project': None, 'target': 'sibling'})[0])
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("INSERT INTO project_roots VALUES ('conflicting',?)", (r'C:\Project',))
            with self.assertRaises(ValueError):
                codex.desktop_project_id(source, {})

    def test_model_and_effort_inheritance_and_restore_after_first_turn(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("ALTER TABLE threads ADD model TEXT DEFAULT 'gpt-6.3-astra'")
            db.execute("ALTER TABLE threads ADD reasoning_effort TEXT DEFAULT 'ultra'")
        result = self.mcp([('tools/call', {'name':'handoff_execute', 'arguments':{'thread_id':'source'}})])[0]
        self.assertFalse(result['isError'], result)
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        settings = [x['params'] for x in trace if x.get('method') == 'thread/settings/update']
        self.assertEqual(settings, [{'threadId':'new-thread', 'model':'gpt-6.3-astra', 'effort':'ultra'}]*2)
        turn = next(x['params'] for x in trace if x.get('method') == 'turn/start')
        self.assertEqual(turn['effort'], 'low')
        with patch.object(codex, 'AppServer') as app:
            app.send.return_value = {'data':[{'model':'default-model', 'isDefault': True,
                    'supportedReasoningEfforts':[{'reasoningEffort':'medium'}], 'defaultReasoningEffort':'medium'}]}
            model, effort, note = codex.choose_settings(app, 'unavailable', 'ultra')
            self.assertEqual((model, effort), ('default-model', 'medium'))
            self.assertIn('回退', note)

    def test_completion_rejects_errors_and_different_turns(self):
        import queue
        with patch.object(codex, 'AppServer') as app:
            for status, turn, error in (('failed', 'correct', None), ('completed', 'other', None),
                                        ('interrupted', 'correct', None), ('completed', 'correct', {'code': 42})):
                app.responses = queue.Queue()
                app.responses.put({'method':'turn/completed', 'params':{'threadId':'t',
                                   'turn':{'id':turn,'status':status,'error':error}}})
                app.responses.put(None)
                self.assertFalse(codex.wait_turn_completed(app,'t','correct'))
        result = self.mcp([('tools/call', {'name':'handoff_execute','arguments':{'thread_id':'source'}})],
                          env=dict(self.environment, STUB_TURN_STATUS='failed'))[0]['structuredContent']
        self.assertTrue(result['needs_retry'])
        self.assertFalse(result.get('turn_completed'))
        self.assertNotIn('archive_message', result)
        self.assertNotIn('"queue":', self.trace.read_text(encoding='utf-8'))

    def test_valid_snapshot_and_evidence_required_even_after_turn_completed(self):
        with patch.dict(os.environ, self.environment), patch.object(codex, 'start_delivery_worker'):
            result = codex.handle('handoff_execute', {'thread_id':'source'}, {})['structuredContent']
            receipt = codex.read_delivery_receipt({'id':'source', 'cwd':r'C:\Project'})
            self.assertTrue(codex.handoff_file_available(receipt))
            for name in ('handoff_path', 'snapshot_path', 'evidence_path'):
                path = Path(result[name])
                original = path.read_bytes()
                path.write_bytes(b'broken')
                self.assertFalse(codex.handoff_file_available(receipt), name)
                path.write_bytes(original)
            self.assertTrue(codex.handoff_file_available(receipt))

    def test_busy_source_waits_for_completion_and_duplicate_title_is_rejected(self):
        with patch.dict(os.environ, self.environment):
            request = {'thread_id': 'source'}
            duplicate = codex.handle('handoff_execute', {**request, 'target_title': '项目 V3'}, {})
            self.assertTrue(duplicate['isError'])
            with self.rollout.open('a', encoding='utf8') as file:
                file.write(json.dumps({'type':'event_msg', 'payload':{'type':'task_started'}}) + '\n')
            busy = codex.handle('handoff_execute', request, {})
            self.assertIn('本轮结束', busy['structuredContent']['error'])
            self.assertFalse(self.trace.exists())
            self.assertFalse(codex.delivery_receipt_path('source').exists())

    def test_first_turn_resume_only_replays_verified_snapshot_in_existing_thread(self):
        with patch.dict(os.environ, self.environment), patch.object(codex, 'start_delivery_worker'):
            with patch.dict(os.environ, {'STUB_TURN_STATUS':'failed'}):
                error = codex.handle('handoff_execute', {'thread_id':'source'}, {})['structuredContent']
            self.assertTrue(error['needs_retry'])
            target_log = self.directory / 'retry.jsonl'
            target_log.touch()
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("INSERT INTO threads (id,cwd,project_id,archived,rollout_path) VALUES (?,?,?,?,?)",
                           ('new-thread', r'C:\Project', 'project', 0, str(target_log)))
            with patch.object(codex, 'AppServer') as app:
                def send(method, params, **kwargs):
                    if method == 'thread/resume':
                        return {'thread':{'id':'new-thread', 'cwd':r'C:\Project', 'projectId':'project'}}
                    if method == 'turn/start':
                        self.assertEqual(params['threadId'], 'new-thread')
                        original = next(entry['params']['input'] for entry in map(json.loads,
                            self.trace.read_text(encoding='utf8').splitlines()) if entry.get('method') == 'turn/start')
                        self.assertEqual(params['input'], original)
                        payloads = [{'type':'user_message', 'message':original[0]['text']},
                                    {'type':'task_complete', 'last_agent_message':'已接手'}]
                        target_log.write_text(''.join(json.dumps({'type':'event_msg','payload':dict(p,turn_id='resumed')})+'\n'
                                                      for p in payloads), encoding='utf8')
                        return {'turn':{'id':'resumed'}}
                    return {}
                app.return_value.send.side_effect = send
                app.return_value.responses.get.return_value = {'method':'turn/completed', 'params':{
                    'threadId':'new-thread','turn':{'id':'resumed','status':'completed'}}}
                retry = codex.handle('handoff_execute', {'thread_id':'source','retry_only':True}, {})['structuredContent']
                self.assertTrue(retry['turn_completed'], retry)
                self.assertNotIn('thread/start',[call.args[0] for call in app.return_value.send.call_args_list])

    def test_supplement_is_sent_once_to_same_target_before_archive(self):
        with patch.dict(os.environ, self.environment), patch.object(codex, 'start_delivery_worker'):
            options = {'thread_id':'source'}
            preview = codex.handle('handoff_preview', options, {})['structuredContent']
            with self.rollout.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps({'type':'event_msg','payload':{'type':'user_message',
                             'message':'补充要求只读，password=private-late'}})+'\n')
            result = codex.handle('handoff_execute', {**options, 'handoff_markdown':preview['handoff_markdown'],
                        'source_checkpoint':preview['source_checkpoint']}, {})['structuredContent']
            receipt = codex.read_delivery_receipt({'id':'source','cwd':r'C:\Project'})
            log = self.directory / 'new.jsonl'
            trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
            prompt = next(row['params']['input'][0]['text'] for row in trace if row.get('method')=='turn/start')
            def write_turn(text, turn_id):
                with log.open('a', encoding='utf-8') as stream:
                    for data in ({'type':'task_started'}, {'type':'user_message','message':text},
                                 {'type':'task_complete','last_agent_message':'收到'}):
                        stream.write(json.dumps({'type':'event_msg','payload':dict(data,turn_id=turn_id)})+'\n')
            write_turn(prompt,'turn-1')
            with closing(sqlite3.connect(self.db)) as db, db:
                db.execute("INSERT INTO threads (id,cwd,project_id,archived,rollout_path) VALUES (?,?,?,?,?)",
                           ('new-thread',r'C:\Project','project',0,str(log)))
            args = ['source','new-thread','project',r'C:\Project',receipt['digest']]
            with patch.object(codex,'sidebar_confirmation',return_value=(True,'project')), \
                 patch.object(codex,'AppServer') as app, patch.object(codex.subprocess,'run') as send:
                app.return_value.send.side_effect = self.record_archive
                self.assertFalse(codex.archive_after_delivery(*args,wait=False))
                self.assertFalse(codex.archive_after_delivery(*args,wait=False))
                self.assertFalse(codex.archive_source_row('source')[1])
                send.assert_called_once()
                cmd = send.call_args.args[0]
                self.assertEqual(cmd[cmd.index('--thread')+1], 'new-thread')
                update = cmd[cmd.index('--message')+1]
                self.assertIn('补充要求只读',update)
                self.assertNotIn('private-late',update)
                self.assertIn('补充要求只读',Path(result['handoff_path']).read_text(encoding='utf-8'))
                with log.open('a', encoding='utf8') as file:
                    for data in ({'type':'user_message','message':update}, {'type':'turn_aborted'}):
                        file.write(json.dumps({'type':'event_msg','payload':dict(data,turn_id='failed-update')})+'\n')
                self.assertFalse(codex.archive_after_delivery(*args,wait=False))
                self.assertTrue(codex.handoff_progress('source')['needs_retry'])
                app.return_value.send.return_value = {}
                codex.handle('handoff_execute', {'thread_id':'source','retry_only':True}, {})
                self.assertFalse(codex.archive_after_delivery(*args,wait=False))
                self.assertEqual(send.call_count, 2)
                write_turn(update, 'turn-2')
                receipt = codex.read_delivery_receipt({'id':'source','cwd':r'C:\Project'})
                evidence = Path(result['handoff_path']).parent/'evidence'/(receipt['supplement']['evidence'] + '.md')
                raw = evidence.read_bytes()
                evidence.write_bytes(b'changed')
                self.assertFalse(codex.handoff_file_available(receipt))
                self.assertFalse(codex.archive_after_delivery(*args,wait=False))
                evidence.write_bytes(raw)
                self.assertFalse(codex.archive_after_delivery(*args,wait=False))
                self.assertTrue(codex.archive_after_delivery(*args,wait=False))
                self.assertTrue(codex.archive_source_row('source')[1])
                self.assertEqual(send.call_count, 2)

    def test_rollout(self):
        for count in (6, 8, 10):
            data = codex.read_rollout(self.rollout, count)
            self.assertEqual(len(data['turns']), count * 2)
            self.assertEqual(data['turns'][0]['text'], f'需求 {12-count}')
            self.assertNotIn('隐藏', str(data['turns']))
            self.assertNotIn('AGENTS.md instructions', str(data['turns']))
            self.assertIn('最新摘要', data['summary'])
            self.assertIn('压缩里程碑', data['summary'])
            self.assertEqual(data['context_usage']['display'], '72.7K / 475K (15.3%), compactions=1')
        with self.assertRaises(ValueError):
            codex.read_rollout(self.rollout, 11)

    def test_paths_titles(self):
        self.assertEqual(codex.normalize_path(r'\\?\C:\Project'), r'C:\Project')
        self.assertEqual(codex.normalize_path(r'\\?\UNC\server\share'), r'\\server\share')
        self.assertEqual(codex.display_title({'id': 'id', 'name': 'custom', 'title': 'title'}), 'custom')
        self.assertEqual(codex.display_title({'id': 'id', 'title': 'first\nsecond'}), 'first')
        self.assertEqual(codex.display_title({'id': 'id'}), 'id')

    def test_mutation_requires_a_source(self):
        replies = self.mcp([('tools/call', {'name': name, 'arguments': {}})
                            for name in ('handoff_execute', 'handoff_defer')])
        for reply in replies:
            self.assertTrue(reply['isError'])
            self.assertIn('源会话', reply['structuredContent']['error'])
        self.assertFalse(self.trace.exists())

    def test_mcp_roundtrip(self):
        original = self.db.read_bytes()
        replies = self.mcp([
            ('initialize', {}), ('tools/list', {}), ('resources/list', {}),
            ('resources/read', {'uri': codex.URI}),
            ('tools/call', {'name': 'open_handoff_panel', 'arguments': {}}),
            ('tools/call', {'name': 'handoff_preview', 'arguments': {}, '_meta': {'threadId': 'source'}}),
            ('tools/call', {'name': 'handoff_execute', 'arguments': {'thread_id': 'source', 'custom_note': 'Bearer super-secret'}}),
        ])
        self.assertEqual(replies[0]['serverInfo']['name'], 'codex-handoff')
        self.assertEqual(len(replies[1]['tools']), 6)
        self.assertIn('ui/initialize', replies[3]['contents'][0]['text'])
        preview = replies[4]['structuredContent']
        self.assertEqual(preview['next_title'], '项目 V4')
        self.assertEqual({row['id'] for row in preview['threads']}, {'source', 'sibling'})
        self.assertEqual({row['id'] for row in preview['recent_threads']}, {'source', 'sibling', 'elsewhere'})
        self.assertEqual(replies[5]['structuredContent']['current']['id'], 'source')
        self.assertNotIn('handoff_markdown', preview)
        self.assertEqual(len(re.findall(r'^## [1-6]\. ', replies[5]['structuredContent']['handoff_markdown'], re.M)), 6)
        created = replies[6]['structuredContent']
        self.assertTrue(created['queued'], created)
        self.assertTrue(created['delivery_confirmed'])
        self.assertTrue(created['turn_completed'])
        self.assertIn('新会话出现在原项目', created['archive_message'])
        self.assertIn('自动归档旧会话', created['archive_message'])
        self.assertEqual(created['url'], 'codex://threads/new-thread')
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(trace[0]['params']['clientInfo']['name'], 'Codex Desktop')
        self.assertEqual(trace[2]['params'], {
            'cwd': r'C:\Project', 'approvalPolicy': 'on-request', 'sandbox': 'workspace-write',
            'projectId': 'project',
        })
        self.assertEqual(trace[3]['params'], {'threadId': 'new-thread', 'name': '项目 V4'})
        self.assertEqual(trace[4]['method'], 'turn/start')
        self.assertEqual(trace[4]['params']['threadId'], 'new-thread')
        self.assertEqual(trace[4]['params']['effort'], 'low')
        self.assertFalse(any('queue' in row for row in trace))
        prompt = trace[4]['params']['input'][0]['text']
        self.assertNotIn('private-value', prompt)
        self.assertNotIn('super-secret', prompt)
        self.assertLessEqual(len(prompt), 2000)
        path = Path(created['handoff_path'])
        self.assertIn(str(path), prompt)
        actual = path.read_text(encoding='utf-8')
        self.assertIn('需求 0', actual)
        self.assertIn('Bearer [REDACTED]', actual)
        self.assertIn('接手摘要', prompt)
        self.assertIn('需求 0', prompt)
        with patch.object(os, 'environ', {**os.environ, 'CODEX_HOME': str(self.directory)}):
            self.assertEqual(codex.handoff_store().resolve('new-thread'), created['task_id'])
        self.assertEqual(self.db.read_bytes(), original)

    def test_queue_failure_preserves_created_id(self):
        env = dict(self.environment, STUB_TURN_FAIL='1', STUB_QUEUE_FAIL='1')
        request = ('tools/call', {'name': 'handoff_execute', 'arguments': {'thread_id': 'source'}})
        result = self.mcp([request], env=env)[0]
        self.assertTrue(result['isError'])
        self.assertFalse(result['structuredContent']['queued'])
        self.assertNotIn('archive_message', result['structuredContent'])
        self.assertEqual(result['structuredContent']['threadId'], 'new-thread')
        repeated = self.mcp([request])[0]
        self.assertEqual(repeated['structuredContent']['threadId'], 'new-thread')
        self.assertFalse(repeated['structuredContent']['queued'])
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(sum(row.get('method') == 'thread/start' for row in trace), 1)
        self.assertEqual(sum('queue' in row for row in trace), 1)

    def test_source_saves_first_and_later_handoffs_before_starting_target(self):
        def call(name, thread_id, env=None):
            reply = self.mcp([('tools/call', {'name': name, 'arguments': {'thread_id': thread_id}})], env=env)[0]
            self.assertFalse(reply['isError'], reply)
            return reply['structuredContent']

        first = call('handoff_preview', 'source')
        path = Path(first['handoff_path'])
        self.assertFalse(first['handoff_exists'])
        self.assertFalse(path.exists())
        env = dict(self.environment, STUB_EXPECT_HANDOFF=str(path))
        created = call('handoff_execute', 'source', dict(env, STUB_NEW_THREAD='sibling'))
        self.assertTrue(created['handoff_created'])
        self.assertIn('需求 0', path.read_text(encoding='utf-8'))

        next_rollout = self.directory / 'followup.jsonl'
        next_rollout.write_text(json.dumps({'type': 'event_msg', 'payload': {
            'type': 'user_message', 'message': '接续会话新增的验收要求'}}) + '\n', encoding='utf-8')
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('UPDATE threads SET rollout_path = ? WHERE id = ?', (str(next_rollout), 'sibling'))
        following = call('handoff_preview', 'sibling')
        self.assertTrue(following['handoff_exists'])
        self.assertEqual(following['handoff_path'], str(path))
        updated = call('handoff_execute', 'sibling', dict(env, STUB_EXPECT_HANDOFF_TEXT='接续会话新增的验收要求'))
        self.assertFalse(updated['handoff_created'])
        self.assertEqual(updated['handoff_path'], str(path))
        self.assertIn('接续会话新增的验收要求', path.read_text(encoding='utf-8'))
        self.assertEqual(len(list(path.parent.joinpath('history').glob('*.md'))), 1)

    def test_handoff_save_failure_never_starts_target(self):
        source = {'id': 'source', 'cwd': str(self.directory), 'display_title': '项目'}
        with patch.object(os, 'environ', self.environment), \
             patch.object(codex.HandoffStore, 'save', side_effect=PermissionError('cannot save')), \
             patch.object(codex, 'AppServer') as app:
            result = codex.execute({'handoff_markdown': '当前任务'}, {'current': source, 'next_title': '项目 V1'})
        self.assertIn('未创建新会话', result['error'])
        self.assertFalse(result['queued'])
        app.assert_not_called()

    def test_self_contained(self):
        installed = self.directory / '测试安装 copy'
        shutil.copytree(PLUGIN, installed)
        shutil.copytree(ROOT / 'shared', installed / 'bin/shared', ignore=shutil.ignore_patterns('__pycache__'), dirs_exist_ok=True)
        config = json.loads((installed / '.mcp.json').read_text(encoding='utf-8'))['mcpServers']['codex_handoff']
        self.assertEqual(config['command'], 'python')
        # Codex resolves a declared relative cwd from the installed plugin directory.
        cwd = installed / config['cwd'] if 'cwd' in config else self.directory
        result = self.mcp([
            ('initialize', {}),
            ('tools/list', {}),
            ('resources/list', {}),
            ('resources/read', {'uri': codex.URI}),
            ('tools/call', {'name': 'handoff_preview', 'arguments': {'thread_id': 'source'}}),
        ], command=[sys.executable, *config['args']], cwd=cwd)
        manifest = json.loads((installed / '.codex-plugin/plugin.json').read_text(encoding='utf-8'))
        self.assertEqual(result[0]['serverInfo'], {'name': manifest['name'], 'version': manifest['version']})
        self.assertCountEqual([tool['name'] for tool in result[1]['tools']], [tool['name'] for tool in codex.TOOLS])
        self.assertEqual([resource['uri'] for resource in result[2]['resources']], [codex.URI])
        panel = result[3]['contents'][0]['text']
        self.assertIn('ui/initialize', panel)
        self.assertIn(f"appInfo:{{name:'{manifest['name']}',version:'{manifest['version']}'}}", panel)
        self.assertFalse(result[4]['isError'], result[4])

    def test_large_handoff_stays_in_file_without_cli_truncation(self):
        body = '字' * 20000 + '\U0001f600' * 10000 + '\n保留尾部验收要求'
        result = self.mcp([('tools/call', {'name': 'handoff_execute', 'arguments': {
            'thread_id': 'source', 'handoff_markdown': body}})])[0]['structuredContent']
        actual = Path(result['handoff_path']).read_text(encoding='utf-8')
        self.assertIn(body.splitlines()[0], Path(result['evidence_path']).read_text(encoding='utf-8'))
        self.assertLess(len(actual), 8000)
        self.assertIn('保留尾部验收要求', actual)
        turn = next(row for row in map(json.loads, self.trace.read_text(encoding='utf-8').splitlines())
                    if row.get('method') == 'turn/start')
        prompt = turn['params']['input'][0]['text']
        self.assertIn(result['handoff_path'], prompt)
        self.assertLess(len(prompt), 2000)
        self.assertIn('请先用 5 行以内简明确认', prompt)
        self.assertIn('首轮不要调用任何工具', prompt)
        self.assertIn('等待用户下一步指令', prompt)
        self.assertIn('不要执行项目排查、测试或修改命令', prompt)
        self.assertNotIn('开始前核对尚未验证的内容', prompt)
        self.rollout.write_text(json.dumps({'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': '字' * 9000}}), encoding='utf-8')
        self.assertLess(len(codex.read_rollout(self.rollout)['turns'][0]['text']), 3100)

    def test_lightweight_and_marking(self):
        with patch.dict(os.environ, self.environment), \
             patch.object(codex, 'MONITOR', codex.HealthMonitor(state_dir=self.directory / 'markers')), \
             patch('shared.handoff_core.collect_git_status', side_effect=AssertionError('unexpected Git')), \
             patch('shared.handoff_core.collect_workspace_principles', side_effect=AssertionError('unexpected rules')):
            for name in ('open_handoff_panel', 'handoff_status'):
                result = codex.handle(name, {}, {})
                self.assertFalse(result['isError'], result)
                self.assertNotIn('handoff_markdown', result['structuredContent'])
            for enabled in (True, False):
                result = codex.handle('handoff_defer', {'thread_id': 'source', 'enabled': enabled}, {})
                self.assertFalse(result['isError'], result)
                self.assertEqual(result['structuredContent']['health']['handoff_pending'], enabled)

    def test_worktree_handoff_inherits_desktop_sidebar_project(self):
        settings = self.directory / '.codex-global-state.sqlite'
        with closing(sqlite3.connect(settings)) as connection, connection:
            connection.execute('CREATE TABLE settings (scope, key, value)')
            values = {'thread-project-assignments': {'source': {'projectKind': 'local', 'projectId': 'sidebar-id'}},
                      'app-server-project-id-by-legacy-project-id-by-host': {
                          'local:' + str(self.directory): {'sidebar-id': 'native-project-id'}}}
            connection.executemany('INSERT INTO settings VALUES (?, ?, ?)',
                                   [('global', key, json.dumps(value)) for key, value in values.items()])
            connection.commit()
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE threads SET project_id = NULL WHERE id = 'source'")
        request = ('tools/call', {'name': 'handoff_execute', 'arguments': {'thread_id': 'source'}})
        original = settings.read_bytes()
        result = self.mcp([request])[0]['structuredContent']
        self.assertTrue(result['queued'], result)
        self.assertEqual(result['projectId'], 'native-project-id')
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(trace[2]['params']['cwd'], r'C:\Project')
        self.assertEqual(trace[2]['params']['projectId'], 'native-project-id')
        self.assertEqual(settings.read_bytes(), original)
        # This case represents an independent first handoff with a rejected project assignment.
        for receipt in (self.directory / 'session-handoff' / 'deliveries').glob('*.json'):
            receipt.unlink()
        self.trace.write_text('', encoding='utf-8')
        ignored = self.mcp([request], env=dict(self.environment, STUB_IGNORE_PROJECT='1'))[0]['structuredContent']
        self.assertEqual(ignored['threadId'], 'new-thread')
        self.assertFalse(ignored['queued'])
        self.assertFalse(ignored['project_confirmed'])
        self.assertEqual((ignored['stage'], ignored['status']), ('configure', 'blocked'))
        lookup = ('tools/call', {'name': 'handoff_progress', 'arguments': {'thread_id': 'source'}})
        blocked = self.mcp([lookup])[0]['structuredContent']
        self.assertFalse(blocked['project_confirmed'])
        self.assertEqual((blocked['stage'], blocked['status']), ('configure', 'blocked'))
        self.assertEqual(blocked['url'], ignored['url'])
        self.assertNotIn('"turn/start"', self.trace.read_text(encoding='utf-8'))
        self.assertNotIn('"queue"', self.trace.read_text(encoding='utf-8'))
        for receipt in (self.directory / 'session-handoff' / 'deliveries').glob('*.json'):
            receipt.unlink()
        self.trace.write_text('', encoding='utf-8')
        repaired = self.mcp([request], env=dict(self.environment, STUB_IGNORE_PROJECT='1', STUB_ASSIGN_PROJECT='1'))[0]['structuredContent']
        self.assertTrue(repaired['queued'], repaired)
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        metadata = next(index for index, row in enumerate(trace) if row.get('method') == 'thread/metadata/update')
        turn = next(index for index, row in enumerate(trace) if row.get('method') == 'turn/start')
        self.assertEqual(trace[metadata]['params'], {'threadId': 'new-thread', 'projectId': 'native-project-id'})
        self.assertLess(metadata, turn)

    def test_delivery_requires_matching_project_and_native_user_message(self):
        expected = '## 1. 交接元信息\n本单正文\n'
        previous = os.environ.get('CODEX_HOME')
        self.addCleanup(os.environ.pop, 'CODEX_HOME', None) if previous is None else self.addCleanup(
            os.environ.__setitem__, 'CODEX_HOME', previous)
        os.environ['CODEX_HOME'] = str(self.directory)
        self.assertFalse(codex.delivered_to_thread('source', 'project', expected))
        row = {'type':'event_msg', 'payload':{'type':'user_message', 'message':expected}}
        self.rollout.write_text(json.dumps(row) + '\n', encoding='utf-8')
        self.assertTrue(codex.delivered_to_thread('source', 'project', expected))
        self.assertFalse(codex.delivered_to_thread('source', 'other-project', expected))
        row['payload']['type'] = 'agent_message'
        self.rollout.write_text(json.dumps(row) + '\n', encoding='utf-8')
        self.assertFalse(codex.delivered_to_thread('source', 'project', expected))


    def test_open_link_precedes_completion_but_requires_project(self):
        request = lambda name: ('tools/call', {'name': name, 'arguments': {'thread_id': 'source'}})
        self.mcp([request('handoff_execute')])
        def progress():
            return self.mcp([request('handoff_progress')])[0]['structuredContent']

        target_log = self.directory / 'target.jsonl'
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("INSERT INTO threads (id,cwd,rollout_path,project_id,archived) VALUES (?,?,?,?,?)",
                               ('new-thread', r'C:\Project', str(target_log), 'project', 0))
        pending = progress()
        self.assertEqual(pending['url'], 'codex://threads/new-thread')
        self.assertEqual((pending['stage'], pending['status']), ('send', 'waiting'))
        self.assertTrue(codex.valid_started_at(pending['started_at']))
        self.assertFalse(pending['ready'])
        self.assertFalse(pending['archived'])
        turn = next(entry for entry in map(json.loads, self.trace.read_text(encoding='utf-8').splitlines())
                    if entry.get('method') == 'turn/start')
        prompt = turn['params']['input'][0]['text']
        def write_target(*events):
            target_log.write_text(''.join(json.dumps({'type': 'event_msg', 'payload': event}) + '\n'
                                          for event in events), encoding='utf-8')
        user = {'type': 'user_message', 'message': prompt, 'turn_id': 'turn-1'}
        write_target(user)
        received = progress()
        self.assertIn('首轮', received['message'])
        self.assertEqual((received['stage'], received['status']), ('confirm', 'waiting'))
        write_target(user, {'type': 'turn_aborted'})
        interrupted = progress()
        self.assertEqual(interrupted['url'], 'codex://threads/new-thread')
        self.assertEqual((interrupted['stage'], interrupted['status']), ('confirm', 'retry'))
        self.assertFalse(interrupted['ready'])
        self.assertFalse(interrupted['archived'])
        write_target(user, {'type': 'task_started'}, {'type': 'task_complete'})
        self.assertFalse(progress().get('turn_completed', False))
        write_target(user, {'type': 'task_complete', 'turn_id': 'turn-1', 'last_agent_message': '已接手'})
        on_sidebar = progress()
        self.assertIn('原会话暂时保留', on_sidebar['message'])
        self.assertEqual((on_sidebar['stage'], on_sidebar['status']), ('sidebar', 'waiting'))
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory)}), \
             patch.object(codex, 'sidebar_confirmation', return_value=(True, '原项目测试')):
            archive = codex.handoff_progress('source')
            self.assertIn('等待原会话归档', archive['message'])
            self.assertEqual((archive['stage'], archive['status']), ('archive', 'waiting'))
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE threads SET project_id='other' WHERE id='new-thread'")
        pending = progress()
        self.assertFalse(pending['project_confirmed'])
        self.assertEqual((pending['stage'], pending['status']), ('configure', 'waiting'))
        self.assertNotIn('url', pending)
        self.assertIn('原项目', pending['message'])
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE threads SET project_id='project' WHERE id='new-thread'")
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory)}):
            for settings in (
                {'projectless-thread-ids': ['new-thread']},
                {'thread-project-assignments': {'new-thread': {'projectKind': 'local', 'projectId': 'different'}}},
            ):
                with self.subTest(settings=settings), patch.object(codex, 'desktop_project_settings', return_value=settings):
                    self.assertFalse(codex.handoff_project_confirmed('source', 'new-thread', r'C:\Project', 'project'))
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE threads SET archived=1 WHERE id='source'")
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory)}), \
             patch.object(codex, 'sidebar_confirmation', side_effect=[(False, '原项目测试'), (True, '原项目测试'), (True, '原项目测试')]):
            hidden = codex.handoff_progress('source')
            self.assertFalse(hidden['ready'])
            self.assertEqual(hidden['url'], 'codex://threads/new-thread')
            self.assertIn('原项目测试', hidden['message'])
            result = codex.handoff_progress('source')
            self.assertTrue(result['ready'])
            self.assertTrue(result['archived'])
            self.assertTrue(result['project_confirmed'])
            self.assertTrue(result['sidebar_confirmed'])
            self.assertEqual(result['url'], 'codex://threads/new-thread')
            self.assertEqual(codex.latest_handoff_progress(), result)
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute("UPDATE threads SET archived=1 WHERE id='new-thread'")
        self.assertNotIn('url', progress())

    def test_repeat_handoff_reuses_target_while_delivery_is_pending(self):
        request = ('tools/call', {'name': 'handoff_execute', 'arguments': {'thread_id': 'source'}})
        env = dict(self.environment, STUB_NEW_THREAD='sibling')
        first = self.mcp([request], env=env)[0]['structuredContent']
        second = self.mcp([request], env=env)[0]['structuredContent']
        self.assertEqual(first['threadId'], 'sibling')
        self.assertEqual(second['threadId'], first['threadId'])
        self.assertEqual(second['title'], first['title'])
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(sum(row.get('method') == 'thread/start' for row in trace), 1)
        self.assertEqual(sum(row.get('method') == 'turn/start' for row in trace), 1)

    def test_reconciles_queue_error_after_codex_already_accepted_item(self):
        request = ('tools/call', {'name': 'handoff_execute', 'arguments': {'thread_id': 'source'}})
        env = dict(self.environment, STUB_TURN_FAIL='1', STUB_QUEUE_FAIL='1', STUB_RETAIN_ON_ERROR='1')
        reply = self.mcp([request], env=env)[0]
        self.assertFalse(reply['isError'])
        self.assertTrue(reply['structuredContent']['queued'])
        self.assertEqual(reply['structuredContent']['threadId'], 'new-thread')

    def test_concurrent_handoff_creates_only_one_target(self):
        gate = self.directory / 'release-start'
        request = ('tools/call', {'name': 'handoff_execute', 'arguments': {'thread_id': 'source', 'handoff_markdown': '内容'}})
        request_file = self.directory / 'request.jsonl'
        request_file.write_text(json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': request[0], 'params': request[1]}) + '\n')
        with request_file.open('rb') as inputs, subprocess.Popen(
                [sys.executable, '-B', '-X', 'utf8', str(PLUGIN / 'bin/server.py')], stdin=inputs,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding='utf-8',
                env=dict(self.environment, STUB_START_GATE=str(gate)), cwd=self.directory) as first:
            try:
                deadline = time.monotonic() + 8
                while time.monotonic() < deadline:
                    if self.trace.is_file() and '"thread/start"' in self.trace.read_text(encoding='utf-8'):
                        break
                    time.sleep(.025)
                else:
                    self.fail('The first process did not reach thread/start')
                concurrent = self.mcp([request])[0]
                self.assertTrue(concurrent['isError'])
                self.assertIn('正在处理中', concurrent['structuredContent']['error'])
            finally:
                gate.touch()
                stdout, stderr = first.communicate(timeout=15)
            self.assertEqual(first.returncode, 0, stderr)
            self.assertEqual(json.loads(stdout)['result']['structuredContent']['threadId'], 'new-thread')
        repeated = self.mcp([request])[0]['structuredContent']
        self.assertEqual(repeated['threadId'], 'new-thread')
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(sum(row.get('method') == 'thread/start' for row in trace), 1)
        self.assertEqual(sum(row.get('method') == 'turn/start' for row in trace), 1)

    def test_delivery_fallback_starts_only_the_matching_queued_item(self):
        target, project, cwd = 'target', 'project', r'C:\Project'
        message = 'exact handoff payload'
        entry = {'id': 'queued-item', 'input': [{'type': 'text', 'text': message}]}
        replies = {'thread/queue/list': {'data': [entry]}, 'thread/resume': {'thread': {'projectId': project, 'cwd': cwd}}}
        with patch.object(codex, 'AppServer') as app, patch.object(codex, 'locate_codex', return_value='stub'), \
             patch.object(codex, 'delivered_to_thread', return_value=False):
            server = app.return_value
            server.send.side_effect = lambda method, *args, **kwargs: replies.get(method, {})
            server.responses.get.return_value = {'method': 'turn/completed', 'params': {'threadId': target}}
            codex.resume_queued_delivery(target, project, cwd, codex.delivery_digest('unrelated'))
            server.send.assert_called_with('thread/queue/list', {'threadId': target})
            codex.resume_queued_delivery(target, project, cwd, codex.delivery_digest(message))
            server.send.assert_called_with('thread/queue/start', {'threadId': target, 'queuedSubmissionId': 'queued-item'})
            server.responses.get.assert_called_once()

    def test_archive_waits_for_desktop_confirmation_even_after_completed_delivery(self):
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory)}), \
             patch.object(codex, 'handoff_project_confirmed', return_value=True), \
             patch.object(codex, 'delivered_to_thread', return_value=True) as delivered, \
             patch.object(codex, 'sidebar_confirmation', side_effect=[(False, '项目'), (True, '项目')]), \
             patch.object(codex, 'locate_codex', return_value='stub'), patch.object(codex, 'AppServer') as app:
            self.save_archive_receipt()
            app.return_value.send.side_effect = self.record_archive
            args = ('source', 'sibling', 'project', r'C:\Project', 'digest')
            self.assertFalse(codex.archive_after_delivery(*args, wait=False))
            app.assert_not_called()
            self.assertTrue(codex.archive_after_delivery(*args, wait=False))
            self.assertTrue(delivered.call_args.kwargs['completed'])
            app.return_value.send.assert_called_with('thread/archive', {'threadId': 'source'})

    def test_archive_waits_for_delivery_and_source_turn_completion(self):
        started = json.dumps({'type': 'event_msg', 'payload': {'type': 'task_started'}})
        completed = json.dumps({'type': 'event_msg', 'payload': {'type': 'task_complete'}})
        filler = json.dumps({'text': 'x' * 70000})
        self.rollout.write_text('\n'.join((started, filler, '')), encoding='utf-8')
        self.assertTrue(codex.source_turn_running(self.rollout))

        def delivered(*args, **kwargs):
            self.assertFalse(server.send.called)
            if check.call_count == 3:
                with self.rollout.open('a', encoding='utf-8') as stream:
                    stream.write(completed + '\n')
            return check.call_count >= 2

        with patch.object(os, 'environ', {**os.environ, 'CODEX_HOME': str(self.directory)}), \
             patch.object(codex.time, 'sleep'), patch.object(codex, 'locate_codex', return_value='stub'), \
             patch.object(codex, 'handoff_project_confirmed', return_value=True), \
             patch.object(codex, 'sidebar_confirmation', return_value=(True, '项目')), \
             patch.object(codex, 'AppServer') as app, patch.object(codex, 'delivered_to_thread', side_effect=delivered) as check:
            server = app.return_value
            server.send.side_effect = self.record_archive
            self.save_archive_receipt()
            self.assertFalse(codex.archive_after_delivery('source', 'source', 'project', r'C:\Project', 'digest'))
            self.assertTrue(codex.archive_after_delivery('source', 'sibling', 'project', r'C:\Project', 'digest'))
            self.assertEqual(check.call_count, 3)
            server.send.assert_called_with('thread/archive', {'threadId': 'source'})

    def test_delegated_input_and_native_completed_messages(self):
        prompt = '目标\n' + '字' * 4000 + '\n尾部硬约束'
        call = dict(namespace='codex_app', name='create_thread', output=(
            '<codex_delegation>\n  <source_thread_id>source</source_thread_id>\n'
            + '<input>' + prompt + '</input>\n</codex_delegation>'))
        rows = [
            {'type':'response_item', 'payload':dict(call, type='function_call_output')},
            {'type':'event_msg', 'payload':{'type':'item_completed', 'item':dict(call, type='FunctionCallOutput')}},
            {'type':'event_msg', 'payload':{'type':'item_completed', 'item':{
                'type':'UserMessage', 'content':[{'type':'Text', 'text':'用户新要求'}]}}},
            {'type':'event_msg', 'payload':{'type':'item_completed', 'item':{
                'type':'AgentMessage', 'content':[{'type':'Text', 'text':'确认'}]}}},
            {'type':'response_item', 'payload':dict(call, type='function_call_output', name='unrelated')},
        ]
        self.rollout.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        turns = codex.read_rollout(self.rollout)['turns']
        self.assertEqual([turn['role'] for turn in turns], ['user', 'user', 'assistant'])
        self.assertTrue(turns[0]['text'].endswith('尾部硬约束'))
        self.assertEqual(turns[1]['text'], '用户新要求')
        self.assertEqual(turns[2]['text'], '确认')

    def test_deleted_or_archived_target_receipt_starts_fresh_handoff(self):
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory)}):
            source = {'id': 'source', 'cwd': r'C:\Project'}
            receipt = {'source': 'source', 'target': 'missing-target', 'project': 'project',
                       'cwd': r'C:\Project', 'title': '项目 V4', 'queued': True}
            codex.save_delivery_receipt(receipt)
            # Freshly written missing target is kept during the 30s grace window.
            self.assertIsNotNone(codex.read_delivery_receipt(source))
            old = time.time() - 60
            os.utime(codex.delivery_receipt_path('source'), (old, old))
            self.assertIsNone(codex.read_delivery_receipt(source))
            codex.save_delivery_receipt({**receipt, 'target': 'archived'})
            self.assertIsNone(codex.read_delivery_receipt(source))
            codex.save_delivery_receipt({**receipt, 'target': 'sibling'})
            loaded = codex.read_delivery_receipt(source)
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded['target'], 'sibling')

    def test_delayed_sidebar_keeps_source_and_resumes_from_saved_receipt(self):
        prompt = '读取交接文件并确认'
        target_log = self.directory / 'handoff-target.jsonl'
        target_log.write_text(''.join(json.dumps({'type': 'event_msg', 'payload': event}) + '\n' for event in (
            {'type': 'user_message', 'message': prompt}, {'type': 'task_complete'},
        )), encoding='utf-8')
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE threads SET cwd=?, project_id='project', rollout_path=? WHERE id='sibling'",
                         (r'C:\Project', str(target_log)))
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory)}), \
             patch.object(codex, 'sidebar_confirmation', return_value=(False, '项目')) as sidebar, \
             patch.object(codex, 'locate_codex', return_value='stub'), patch.object(codex, 'AppServer') as app:
            digest = codex.delivery_digest(prompt)
            receipt = self.save_archive_receipt(digest=digest, completed_at=time.time() - 900)
            args = ('source', 'sibling', 'project', r'C:\Project', digest)
            self.assertFalse(codex.archive_after_delivery(*args, wait=False))
            self.assertEqual(codex.sweep_deferred_archives(), {'archived': [], 'deferred': ['source']})
            self.assertFalse(codex.archive_source_row('source')[1])
            self.assertIn('原会话暂时保留', codex.handoff_progress('source')['message'])
            app.assert_not_called()

            # A stale worker cannot archive against a different target or a deleted handoff file.
            sidebar.return_value = (True, '项目')
            self.assertFalse(codex.archive_after_delivery('source', 'unrelated', 'project', r'C:\Project', digest, wait=False))
            path = codex.handoff_store().path(receipt['task_id'])
            path.unlink()
            self.assertFalse(codex.archive_after_delivery(*args, wait=False))
            self.save_archive_receipt(digest=digest, transfer=True, archive_state=None)
            self.assertFalse(codex.archive_after_delivery(*args, wait=False))
            app.assert_not_called()
            self.save_archive_receipt(digest=digest)
            # An RPC response alone is not enough if the read-back still shows an active source.
            self.assertFalse(codex.archive_after_delivery(*args, wait=False))
            app.return_value.send.side_effect = self.record_archive
            self.assertEqual(codex.sweep_deferred_archives(), {'archived': ['source'], 'deferred': []})
            app.return_value.send.assert_called_with('thread/archive', {'threadId': 'source'})
            self.assertTrue(codex.archive_source_row('source')[1])
            saved = codex.read_delivery_receipt({'id': 'source', 'cwd': r'C:\Project'})
            self.assertTrue(saved['sidebar_verified'])
            sidebar.return_value = (False, '项目')
            self.assertTrue(codex.handoff_progress('source')['ready'])
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE threads SET archived=0 WHERE id='source'")
            self.assertEqual(codex.sweep_deferred_archives(), {'archived': [], 'deferred': []})
            self.assertFalse(codex.archive_after_delivery(*args, wait=False))
            self.assertFalse(codex.archive_source_row('source')[1])

    @unittest.skipUnless(os.name == 'nt', 'Windows UI Automation command')
    def test_sidebar_confirmation_requires_unique_project_row_and_new_probe(self):
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute('CREATE TABLE projects (id TEXT, name TEXT)')
            conn.execute("INSERT INTO projects VALUES ('project', '示例项目')")
            conn.execute("UPDATE threads SET name='项目 V4', project_id='project' WHERE id='sibling'")
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory), 'CODEX_HANDOFF_SIDEBAR_PROBE': 'fake-overlay.exe'}), \
             patch.object(codex.subprocess, 'run') as run:
            receipt = self.save_archive_receipt()
            for code, expected in ((0, False), (1, False), (codex.SIDEBAR_ROW_FOUND, True)):
                run.return_value = subprocess.CompletedProcess([], code)
                self.assertEqual(codex.sidebar_confirmation(receipt), (expected, '示例项目'))
            run.assert_called_with(['fake-overlay.exe', '--verify-project-sidebar', '示例项目', '项目 V4'],
                                   timeout=8, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
            run.reset_mock()
            with patch.object(codex, 'sidebar_probe', return_value=None):
                self.assertEqual(codex.sidebar_confirmation(receipt), (False, '示例项目'))
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE threads SET name='项目 V4', project_id='project' WHERE id='elsewhere'")
            self.assertEqual(codex.sidebar_confirmation(receipt), (False, '示例项目'))
            run.assert_not_called()

    def test_writer_lock_defers_archive_cleanly_and_sweep_retries_later(self):
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory)}), \
             patch.object(codex.time, 'sleep'), \
             patch.object(codex, 'handoff_project_confirmed', return_value=True), \
             patch.object(codex, 'delivered_to_thread', return_value=True), \
             patch.object(codex, 'sidebar_confirmation', return_value=(True, '项目')), \
             patch.object(codex, 'locate_codex', return_value='stub'), patch.object(codex, 'AppServer') as app:
            self.save_archive_receipt()

            def fail_writer_lock(method, *args, **kwargs):
                if method == 'thread/archive':
                    raise RuntimeError('app-server 请求失败: thread source already has an active writer')
                return {}

            app.return_value.send.side_effect = fail_writer_lock
            self.assertFalse(codex.archive_after_delivery('source', 'sibling', 'project', r'C:\Project', 'digest', wait=True))
            saved = codex.read_delivery_receipt({'id': 'source', 'cwd': r'C:\Project'})
            self.assertEqual(saved['archive_state'], 'deferred_writer_lock')
            progress = codex.handoff_progress('source')
            self.assertFalse(progress['ready'])
            self.assertTrue(progress['archive_deferred'])
            self.assertIn('等待 Codex 释放', progress['message'])

            # Still locked during first sweep -> remains deferred.
            res1 = codex.sweep_deferred_archives()
            self.assertEqual(res1, {'archived': [], 'deferred': ['source']})

            # Lock cleared during next sweep -> archived cleanly and receipt updated.
            app.return_value.send.side_effect = self.record_archive
            res2 = codex.sweep_deferred_archives()
            self.assertEqual(res2, {'archived': ['source'], 'deferred': []})
            saved_after = codex.read_delivery_receipt({'id': 'source', 'cwd': r'C:\Project'})
            self.assertEqual(saved_after['archive_state'], 'archived')

    def test_writer_lock_uses_ui_archive_when_available_and_rejects_duplicate_titles(self):
        with closing(sqlite3.connect(self.db)) as connection, connection:
            connection.execute('CREATE TABLE projects (id TEXT, name TEXT)')
            connection.execute("INSERT INTO projects VALUES ('project', '测试项目')")
            connection.execute("UPDATE threads SET project_id='project' WHERE id='sibling'")
        with patch.dict(os.environ, {'CODEX_HOME': str(self.directory), 'CODEX_HANDOFF_SIDEBAR_PROBE': 'fake-overlay.exe'}), \
             patch.object(codex.time, 'sleep'), \
             patch.object(codex, 'handoff_project_confirmed', return_value=True), \
             patch.object(codex, 'delivered_to_thread', return_value=True), \
             patch.object(codex, 'sidebar_confirmation', return_value=(True, '测试项目')), \
             patch.object(codex, 'locate_codex', return_value='stub'), patch.object(codex, 'AppServer') as app:
            receipt = self.save_archive_receipt()

            def fail_writer_lock(method, *args, **kwargs):
                if method == 'thread/archive':
                    raise RuntimeError('app-server 请求失败: thread source already has an active writer')
                return {}

            app.return_value.send.side_effect = fail_writer_lock

            def fake_ui_archive(cmd, **kwargs):
                self.assertEqual(cmd, ['fake-overlay.exe', '--archive-project-chat', '测试项目', '项目 V1', '项目 V3'])
                with closing(sqlite3.connect(self.db)) as conn, conn:
                    conn.execute("UPDATE threads SET archived = 1 WHERE id = 'source'")
                return subprocess.CompletedProcess(cmd, codex.SIDEBAR_ROW_FOUND)

            with patch.object(codex.subprocess, 'run', side_effect=fake_ui_archive) as runner:
                self.assertTrue(codex.archive_after_delivery('source', 'sibling', 'project', r'C:\Project', 'digest', wait=True))
                runner.assert_called_once()
            saved = codex.read_delivery_receipt({'id': 'source', 'cwd': r'C:\Project'})
            self.assertEqual(saved['archive_state'], 'archived')

            # Duplicate unarchived source title in same project must refuse UI archive safely.
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE threads SET archived = 0 WHERE id = 'source'")
                conn.execute("INSERT INTO threads (id, name, title, cwd, rollout_path, project_id, source, originator, approval_mode, archived, thread_source, updated_at) VALUES ('dup', '项目 V1', '', ?, ?, 'project', 'vscode', 'Codex Desktop', 'on-request', 0, '', 2)", (r'C:\Project', str(self.rollout)))
            with patch.object(codex.subprocess, 'run') as runner:
                self.assertFalse(codex.ui_archive_source(receipt, allow_hover=True))
                runner.assert_not_called()
