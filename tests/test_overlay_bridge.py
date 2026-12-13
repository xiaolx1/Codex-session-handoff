"""Exercise the overlay CLI against isolated host data and a Codex CLI stub."""
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from test_codex_handoff import STUB

ROOT = Path(__file__).resolve().parents[1]
BRIDGE = ROOT / 'overlay/bridge.py'
SPEC = importlib.util.spec_from_file_location('overlay_bridge', BRIDGE)
bridge = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bridge)


class OverlayBridgeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.trace = self.root / 'trace.jsonl'
        stub = self.root / 'codex_stub.py'
        stub.write_text(STUB, encoding='utf-8')
        self.env = dict(os.environ, CODEX_HOME=str(self.root), CODEX_CLI_PATH=str(stub),
                        STUB_TRACE=str(self.trace), HANDOFF_HEALTH_STATE_DIR=str(self.root / 'health'))
        for key in ('STUB_QUEUE_FAIL', 'HANDOFF_YELLOW_TOKENS', 'HANDOFF_YELLOW_RATIO',
                    'HANDOFF_ORANGE_POST_COMPACTION_TOKENS', 'HANDOFF_ORANGE_COMPACTION_COUNT'):
            self.env.pop(key, None)

        self.rollout = self.root / 'rollout.jsonl'
        self.write_rows(self.rollout, {'type': 'event_msg', 'payload': {'type': 'user_message',
            'message': '验收完成，接着核验配置'}}, {'type': 'event_msg', 'payload': {'type': 'token_count',
            'info': {'model_context_window': 475000, 'last_token_usage': {
                'input_tokens': 160000, 'cached_input_tokens': 150000}}}})
        sibling_rollout = self.root / 'rollout-sibling.jsonl'
        sibling_rollout.write_bytes(self.rollout.read_bytes())
        self.db = self.root / 'state_5.sqlite'
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('CREATE TABLE threads (id, name, title, cwd, rollout_path, source, originator, archived, updated_at)')
            rows = [('source', '项目 V1', '其他标题', 'vscode', 'Codex Desktop', 1),
                    ('sibling', '项目 V3', '', 'vscode', 'Codex Desktop', 2),
                    ('cli', '项目 V1', '', 'cli', 'OpenAI Codex', 3)]
            db.executemany('INSERT INTO threads VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)',
                           [(key, name, title, str(self.root), str(sibling_rollout if key == 'sibling' else self.rollout), source, originator, updated)
                            for key, name, title, source, originator, updated in rows])
    @staticmethod
    def write_rows(path, *rows):
        with path.open('a', encoding='utf-8') as stream:
            for row in rows:
                stream.write(json.dumps(row) + '\n')

    def cli(self, *args):
        process = subprocess.run([sys.executable, '-B', str(BRIDGE), *args], env=self.env,
                                 capture_output=True, encoding='utf-8', timeout=40)
        data = json.loads(process.stdout)
        self.assertEqual(process.returncode, 0, data)
        self.assertTrue(data['ok'], data)
        return data

    def test_codex_title_status_skips_git(self):
        with patch.dict(os.environ, {'CODEX_HOME': str(self.root)}), \
             patch('shared.handoff_core.collect_git_status', side_effect=AssertionError('unexpected Git')), \
             patch('shared.handoff_core.collect_workspace_principles', side_effect=AssertionError('unexpected rules')):
            data = bridge.status('codex', '项目 V1 — Codex')
        self.assertEqual(data['id'], 'source')
        self.assertEqual(data['resolution'], 'title')
        self.assertEqual(data['next_title'], '项目 V4')
        self.assertEqual(data['health']['state'], 'green')
        self.assertEqual(data['health']['current_input_tokens'], 160000)
        self.assertTrue(data['can_execute'])
        self.assertTrue(data['source_confirmed'])
        self.assertTrue(data['source_token'])

    def test_ambiguous_or_missing_title_requires_selection(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("INSERT INTO threads SELECT 'other', name, title, 'D:\\Other', rollout_path, source, "
                       "originator, archived, 5 FROM threads WHERE id = 'source'")
        for hint, reason in (('项目 V1 — Codex', 'duplicate'), ('项目 V', 'unknown'), ('Codex', 'shell'),
                             ('', 'shell'), ('未匹配', 'unknown'), ('项目 V3 的记录', 'unknown')):
            with self.subTest(title=hint):
                result = self.cli('status', '--host', 'codex', '--title', hint)
                self.assertIsNone(result['id'])
                self.assertFalse(result['source_confirmed'])
                self.assertFalse(result['can_execute'])
                self.assertEqual(result['resolution'], 'choose')
                self.assertEqual(result['choice_reason'], reason)
                self.assertEqual(result['health']['compression_state'], 'gray')
                candidates = {row['id'] for row in result['candidates']}
                self.assertNotIn('cli', candidates)
                self.assertIn('source', candidates)
                self.assertIn('other', candidates)
                if hint.startswith('项目 V1'):
                    self.assertEqual({'source', 'other'}, candidates)
        chosen = self.cli('status', '--host', 'codex', '--id', 'source')
        self.assertEqual(chosen['cwd'], str(self.root))
        self.assertEqual(chosen['resolution'], 'id')
        self.assertTrue(chosen['source_confirmed'])
        self.assertTrue(chosen['source_token'])

    def test_attached_records_do_not_compete_for_overlay_source(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute('ALTER TABLE threads ADD COLUMN attached_thread_parent_id TEXT')
            db.execute("INSERT INTO threads SELECT 'attached', name, title, cwd, rollout_path, source, "
                       "originator, archived, 5, id FROM threads WHERE id = 'source'")
        data = self.cli('status', '--host', 'codex', '--title', '项目 V1', '--chat-header')
        self.assertEqual(data['id'], 'source')
        self.assertEqual(data['health']['current_input_tokens'], 160000)
        choices = self.cli('status', '--host', 'codex', '--title', '未匹配')['candidates']
        self.assertEqual({choice['id'] for choice in choices}, {'source', 'sibling'})
        self.assertEqual(self.cli('status', '--host', 'codex', '--id', 'attached')['id'], 'attached')
        args = ['--host', 'codex', '--id', 'source', '--source-token', data['source_token'],
                '--host-title=项目 V1', '--chat-header']
        self.assertEqual(self.cli('preview', *args)['mode'], 'preview')
        deferred = self.cli('defer', *args)
        self.assertTrue(deferred['health']['handoff_pending'])
        self.assertEqual(deferred['resolution'], 'title')
        self.assertEqual(self.cli('execute', *args)['id'], 'new-thread')

    def test_chat_header_preserves_literal_title_and_requires_boolean(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE threads SET name = 'Codex' WHERE id = 'source'")
            db.execute("UPDATE threads SET name = '项目 V3 — Codex' WHERE id = 'sibling'")
            db.execute("UPDATE threads SET name = '项目 V3', source = 'vscode' WHERE id = 'cli'")
        requests = [
            {'title': 'Codex'}, {'title': 'Codex', 'chat_header': False},
            {'title': 'Codex', 'chat_header': 'true'}, {'title': 'Codex', 'chat_header': 1},
            {'title': '  ', 'chat_header': True}, {'title': 'codex', 'chat_header': True},
            {'title': '项目 V3 — Codex'}, {'title': 'Codex — Codex'},
            {'title': '项目 V3 — Codex', 'chat_header': True}, {'title': '项目 V3', 'chat_header': True},
        ]
        payload = ''.join(json.dumps({'host': 'codex', **request}) + '\n' for request in requests)
        worker = subprocess.run([sys.executable, '-B', str(BRIDGE), 'serve-status'], env=self.env,
                                input=payload, capture_output=True, encoding='utf-8', timeout=20, check=True)
        result = [json.loads(line) for line in worker.stdout.splitlines()]
        self.assertEqual([(data['id'], data.get('choice_reason')) for data in result],
                         [(None, 'shell')] * 5 + [('source', None), (None, 'duplicate'), (None, 'shell'),
                                                 ('sibling', None), ('cli', None)])
        token = result[5]['source_token']
        self.assertEqual(self.cli('preview', '--host', 'codex', '--id', 'source',
                                  '--source-token', token, '--host-title=Codex', '--chat-header')['mode'], 'preview')

    def test_empty_desktop_has_no_automatic_source(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE threads SET archived = 1 WHERE source = 'vscode'")
        result = self.cli('status', '--host', 'codex', '--title', '新会话', '--chat-header')
        self.assertEqual((result['resolution'], result['choice_reason']), ('choose', 'unknown'))
        self.assertEqual(result['candidates'], [])
        self.assertFalse(result['can_execute'])
        self.assertIsNone(result['id'])
        self.assertEqual(self.cli('status', '--host', 'codex', '--id', 'cli')['id'], 'cli')

    def test_stale_host_or_project_denies_execution(self):
        token = self.cli('status', '--host', 'codex', '--title', '项目 V1')['source_token']
        args = ['execute', '--host', 'codex', '--id', 'source', '--source-token', token]
        for case in ('wrong_window', 'duplicate_title', 'moved_source'):
            with self.subTest(case=case):
                if case != 'wrong_window':
                    with closing(sqlite3.connect(self.db)) as db, db:
                        if case == 'duplicate_title':
                            db.execute("UPDATE threads SET name = '项目 V1' WHERE id = 'sibling'")
                        else:
                            db.execute("UPDATE threads SET name = '项目 V3' WHERE id = 'sibling'")
                            db.execute("UPDATE threads SET cwd = 'D:\\Other' WHERE id = 'source'")
                host_title = '项目 V3' if case == 'wrong_window' else '项目 V1'
                task = subprocess.run([sys.executable, '-B', str(BRIDGE), *args, '--host-title', host_title],
                                      env=self.env, capture_output=True, encoding='utf-8', timeout=20)
                self.assertFalse(json.loads(task.stdout)['ok'])
                self.assertFalse(self.trace.exists())

    def test_trusted_title_becoming_duplicate_denies_preview_execute_and_defer(self):
        data = self.cli('status', '--host', 'codex', '--title', '项目 V1', '--chat-header')
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE threads SET name = '项目 V1' WHERE id = 'sibling'")
        args = ['--host', 'codex', '--id', 'source', '--source-token', data['source_token'],
                '--host-title=项目 V1', '--chat-header']
        for command in ('preview', 'execute', 'defer'):
            with self.subTest(command=command):
                task = subprocess.run([sys.executable, '-B', str(BRIDGE), command, *args],
                                      env=self.env, capture_output=True, encoding='utf-8', timeout=20)
                result = json.loads(task.stdout)
                self.assertFalse(result['ok'])
                self.assertIn('重名', result['message'])
        self.assertFalse(self.trace.exists())
        self.assertFalse(self.cli('status', '--host', 'codex', '--id', 'source')['health']['handoff_pending'])

    def test_retry_only_never_starts_a_new_handoff(self):
        task = subprocess.run([sys.executable, '-B', str(BRIDGE), 'execute', '--host', 'codex',
                               '--id', 'source', '--retry-only'], env=self.env, capture_output=True,
                              encoding='utf-8', timeout=20)
        self.assertFalse(json.loads(task.stdout)['ok'])
        self.assertFalse(self.trace.exists())

    def test_preview_modes(self):
        phase = self.cli('preview', '--host', 'codex', '--id', 'source', '--trigger-type', 'phase_close')
        self.assertIn('触发交接类型：阶段收尾交接', phase['handoff_markdown'])
        stop = self.cli('preview', '--host', 'codex', '--id', 'source', '--trigger-type', 'early_stop',
                        '--excluded-attempts', '方案 A 超时，复核本地配置')
        chapter = stop['handoff_markdown'].split('## 3. ')[1].splitlines()
        self.assertEqual(chapter[1], '### 已排除的方案、失败证据与下一步验证动作')
        self.assertEqual(chapter[2], '> 方案 A 超时，复核本地配置')

    def test_codex_execute(self):
        original = self.db.read_bytes()
        status = self.cli('status', '--host', 'codex', '--title', '项目 V1')
        data = self.cli('execute', '--host', 'codex', '--id', status['id'], '--target-title', '项目 V4',
                        '--source-token', status['source_token'], '--host-title', '项目 V1')
        self.assertEqual((data['mode'], data['id'], data['url']), ('created', 'new-thread', 'codex://threads/new-thread'))
        self.assertTrue(data['queued'])
        trace = [json.loads(line) for line in self.trace.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(trace[2]['params']['cwd'], str(self.root))
        self.assertEqual(trace[3]['params']['name'], '项目 V4')
        turn = next(row for row in trace if row.get('method') == 'turn/start')
        self.assertEqual(turn['params']['threadId'], 'new-thread')
        self.assertEqual(turn['params']['effort'], 'low')
        prompt = turn['params']['input'][0]['text']
        self.assertIn('首轮不要调用任何工具', prompt)
        self.assertIn('请先用 5 行以内', prompt)
        self.assertIn('等待用户下一步指令', prompt)
        self.assertIn('不要执行项目排查、测试或修改命令', prompt)
        self.assertIn(data['handoff_path'], prompt)
        self.assertIn('接手摘要', prompt)
        self.assertIn('验收完成，接着核验配置', prompt)
        self.assertTrue(data['delivery_confirmed'])
        self.assertTrue(Path(data['handoff_path']).is_file())
        self.assertEqual(self.db.read_bytes(), original)

    def test_status_worker_preserves_monitor_state(self):
        self.write_rows(self.rollout, {'type': 'event_msg', 'payload': {'type': 'token_count',
            'info': {'model_context_window': 475000, 'last_token_usage': {'input_tokens': 295000}}}})
        payload = json.dumps({'host': 'codex', 'id': 'source'}) + '\n'
        worker = subprocess.run([sys.executable, '-B', str(BRIDGE), 'serve-status'], env=self.env,
                                input=payload * 2, capture_output=True, encoding='utf-8', timeout=20, check=True)
        first, second = [json.loads(line)['health'] for line in worker.stdout.splitlines()]
        self.assertTrue(first['yellow_once_active'])
        self.assertTrue(second['yellow_already_notified'])
        self.assertEqual(first['byte_offset'], second['byte_offset'])


    def test_defer_keeps_same_source_red_in_next_process(self):
        for count in range(3):
            with self.subTest(count=count):
                rollout = self.root / f'low-{count}.jsonl'
                usage = {'type': 'event_msg', 'payload': {'type': 'token_count',
                    'info': {'model_context_window': 475000, 'last_token_usage': {'input_tokens': 60000}}}}
                self.write_rows(rollout, usage)
                for _ in range(count):
                    usage['payload']['info']['last_token_usage']['input_tokens'] += 1000
                    self.write_rows(rollout, {'type': 'event_msg', 'payload': {'type': 'context_compacted'}}, usage)
                with closing(sqlite3.connect(self.db)) as db, db:
                    db.execute("UPDATE threads SET rollout_path = ? WHERE id = 'source'", (str(rollout),))
                original = self.cli('status', '--host', 'codex', '--id', 'source')['health']
                self.assertEqual(original['compression_state'], 'green')
                for command in ('defer', 'status'):
                    data = self.cli(command, '--host', 'codex', '--id', 'source')
                    self.assertEqual(data['resolution'], 'id')
                    health = data['health']
                    self.assertTrue(health['handoff_pending'])
                    self.assertEqual(health['compaction_count'], count)
                    self.assertEqual(health['compression_state'], 'red')
        self.assertFalse(self.cli('status', '--host', 'codex', '--id', 'sibling')['health']['handoff_pending'])
        self.cli('undefer', '--host', 'codex', '--id', 'source')
        self.assertFalse(self.cli('status', '--host', 'codex', '--id', 'source')['health']['handoff_pending'])

    def test_sweep_archives_command_returns_empty_when_none_deferred(self):
        data = self.cli('sweep-archives', '--host', 'codex')
        self.assertEqual(data['archived'], [])
        self.assertEqual(data['deferred'], [])
