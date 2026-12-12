"""Snapshot and incremental delivery cursors need only local JSONL fixtures."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('cursor', ROOT / 'codex-handoff/plugins/codex-handoff/bin/source_cursor.py')
cursor = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cursor)


class SourceCursorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / 'rollout-test.jsonl'
        self.log.touch()

    def append(self, kind, **payload):
        with self.log.open('ab') as f:
            f.write((json.dumps({'type': kind, 'payload': payload}, ensure_ascii=False) + '\n').encode())

    def test_native_messages_late_turn_and_incremental_deduplication(self):
        self.append('event_msg', type='user_message', message='原始用户信息')
        saved = cursor.capture(self.log)
        self.assertNotIn('原始用户信息', json.dumps(saved, ensure_ascii=False))
        self.append('response_item', type='message', role='user', content=[{'text': '原始用户信息'}])
        self.append('event_msg', type='task_started')
        text = '请保留历史 password=hidden\n<environment_context>private</environment_context>'
        self.append('event_msg', type='item_completed', item={'type': 'UserMessage', 'content': [{'text': text}]})
        self.append('response_item', type='message', role='user', content=[{'text': text}])
        self.append('event_msg', type='agent_message', phase='commentary', message='正在计算')
        self.append('response_item', type='message', role='assistant', phase='commentary', content='正在计算')
        self.append('event_msg', type='token_count', info={})
        reply = '已完成，Bearer confidential'
        self.append('event_msg', type='item_completed', item={'type': 'AgentMessage', 'phase': 'final_answer',
                                                            'content': [{'text': reply}]})
        self.append('response_item', type='message', role='assistant', phase='final_answer', content=[{'text': reply}])
        self.append('event_msg', type='task_complete', last_agent_message=reply)
        new, changes = cursor.changes(self.log, json.loads(json.dumps(saved)))
        self.assertEqual(changes, [{'role': 'user', 'text': '请保留历史 password=[REDACTED]'},
                                   {'role': 'assistant', 'text': '已完成，Bearer [REDACTED]'}])
        self.assertEqual(new['byte_offset'], self.log.stat().st_size)
        self.assertEqual(cursor.changes(self.log, new), (new, []))
        self.append('event_msg', type='task_started')
        self.append('event_msg', type='task_complete', last_agent_message=reply)
        self.assertEqual(cursor.changes(self.log, new)[1], changes[-1:])

    def test_tool_evidence_whitelist(self):
        self.append('response_item', type='function_call', name='exec_command', call_id='c1',
                    arguments=json.dumps({'cmd': 'python -B -X utf8 -m unittest discover -s tests -v'}))
        saved = cursor.capture(self.log)
        self.append('response_item', type='function_call_output', call_id='c1',
                    output='Process exited with code 1\nthis output is never forwarded')
        self.append('event_msg', type='item_completed', item={'type': 'CommandExecution',
                    'command': ['pwsh', '-Command', 'pytest -q --name private'], 'exit_code': 0,
                    'aggregated_output': 'sensitive'})
        self.append('event_msg', type='exec_command_end', command=['cat', 'private'], exit_code=0)
        self.append('response_item', type='function_call_output', call_id='c2', name='handoff_execute',
                    output='Exit code: 1\nprivate')
        self.append('event_msg', type='item_completed', item={'type': 'McpToolCall', 'tool': 'handoff_execute',
                                                            'result': 'sensitive'})
        new, changes = cursor.changes(self.log, saved)
        self.assertEqual([m['text'] for m in changes], ['测试命令 unittest 退出码 1', '测试命令 pytest 退出码 0'])
        self.assertFalse(new['calls'])

    def test_progress_system_messages_and_receipts(self):
        saved = cursor.capture(self.log)
        self.append('response_item', type='message', role='user',
                    content='# AGENTS.md instructions\n<INSTRUCTIONS>private</INSTRUCTIONS>')
        self.append('event_msg', type='item_completed', item={'type': 'UserMessage',
                    'content': [{'text': '<permissions instructions>hidden</permissions instructions>'}]})
        self.append('response_item', type='message', role='developer', content='hidden')
        self.append('event_msg', type='agent_message', message='已交接至 [测试 V1](codex://threads/id)，原会话将自动归档。')
        self.append('event_msg', type='agent_message', message='已交接至 **[测试 V1](codex://threads/id)**。'
                    '\n交接文件：[handoff.md](C:/project/handoff.md)')
        self.append('event_msg', type='task_complete', last_agent_message='已交接')
        self.append('event_msg', type='agent_message', message='已交接，但测试结果刚显示失败。')
        self.assertEqual(cursor.changes(self.log, saved)[1],
                         [{'role': 'assistant', 'text': '已交接，但测试结果刚显示失败。'}])

    def test_incomplete_line_retry_then_rotation_and_rewrite(self):
        self.append('event_msg', type='token_count', padding='x' * 1000000)
        saved = cursor.capture(self.log)
        with self.log.open('ab') as f:
            f.write(b'{"type":"event_msg",')
        with self.assertRaises(ValueError):
            cursor.changes(self.log, saved)
        with self.log.open('ab') as f:
            f.write(b'"payload":{"type":"user_message","message":"later"}}\n')
        new, delta = cursor.changes(self.log, saved)
        self.assertEqual(delta, [{'role': 'user', 'text': 'later'}])
        original = self.log.read_bytes()
        self.log.write_bytes(original.replace(b'padding', b'newdata'))
        with self.assertRaises(ValueError):
            cursor.changes(self.log, new)
        self.log.write_bytes(original.replace(b'later', b'other'))
        with self.assertRaises(ValueError):
            cursor.changes(self.log, new)
        self.log.write_bytes(b'')
        with self.assertRaises(ValueError):
            cursor.changes(self.log, new)
        self.log.rename(self.log.with_suffix('.old'))
        self.log.write_bytes(original)
        with self.assertRaises(ValueError):
            cursor.changes(self.log, new)


if __name__ == '__main__':
    unittest.main()
