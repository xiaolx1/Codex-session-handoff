import json
import tempfile
import unittest
from pathlib import Path

from shared.handoff_core import render_handoff_markdown, takeover_instruction
from shared.health_monitor import HealthMonitor, _downsample_trend


def codex(total, cached=0):
    return {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
        'model_context_window': 475000,
        'last_token_usage': {'input_tokens': total, 'cached_input_tokens': cached}}}}


MARKERS = [{'type': 'event_msg', 'payload': {'type': 'context_compacted'}},
           {'type': 'compacted'}, {'type': 'response_item', 'payload': {'content': [
               {'text': '<CONTEXT_SUMMARY>summary</CONTEXT_SUMMARY>'}]}}]


class HealthMonitorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / 'log.jsonl'
        self.state_dir = self.path.parent / 'health'
        self.monitor = HealthMonitor(state_dir=self.state_dir)

    def append(self, *rows):
        with self.path.open('ab') as stream:
            for row in rows:
                stream.write(json.dumps(row).encode() + b'\n')

    def status(self, **kwargs):
        return self.monitor.status(self.path, 'codex', notify=True, **kwargs)

    def test_compression_state_ladder_is_independent_of_window_usage(self):
        self.append(codex(420000))
        for count, expected in enumerate(('green', 'green', 'green', 'yellow', 'orange', 'red', 'red')):
            if count:
                self.append(*MARKERS, codex(420000 + count))
            with self.subTest(count=count):
                data = self.status()
                self.assertEqual(data['compaction_count'], count)
                self.assertEqual(data['context_state'], 'orange')
                self.assertEqual(data['compression_state'], expected)

    def test_manual_pending_overrides_green_at_each_low_count_after_restart(self):
        for count in range(3):
            with self.subTest(count=count):
                self.path = self.state_dir.parent / f'low-{count}.jsonl'
                self.append(codex(40000))
                for index in range(count):
                    self.append(*MARKERS, codex(41000 + index))
                self.assertEqual(self.status()['compression_state'], 'green')
                self.monitor.defer_handoff(self.path, 'codex')
                for monitor in (self.monitor, HealthMonitor(state_dir=self.state_dir)):
                    data = monitor.status(self.path, 'codex')
                    self.assertTrue(data['handoff_pending'])
                    self.assertEqual(data['compaction_count'], count)
                    self.assertEqual(data['compression_state'], 'red')

    def test_yellow_once_and_rearm_after_compaction(self):
        self.append(codex(295000))
        self.assertTrue(self.status()['yellow_once_active'])
        self.append(codex(300000))
        self.assertTrue(self.status()['yellow_already_notified'])
        self.assertFalse(self.status()['yellow_once_active'])
        self.append(codex(390000))
        self.assertTrue(self.status()['orange_once_active'])
        self.assertFalse(self.status()['orange_once_active'])
        self.append(codex(95000), codex(295000))
        self.assertFalse(self.status()['yellow_once_active'])
        self.append(*MARKERS, codex(0))
        self.assertTrue(self.status()['awaiting_post_compaction'])
        self.append(codex(42000), codex(295000))
        self.assertTrue(self.status()['yellow_once_active'])

    def test_frozen_baseline_after_ten_rounds(self):
        self.append(*MARKERS, codex(38000), *MARKERS, codex(42000),
                    *(codex(value) for value in range(48000, 120001, 8000)))
        state = self.status()
        self.assertEqual((state['current_input_tokens'], state['post_compaction_input_tokens'],
                          state['compaction_count'], state['state']), (120000, 42000, 2, 'green'))

    def test_high_baseline_is_observational(self):
        self.append(*MARKERS, codex(42000), *MARKERS, codex(112000), codex(295000))
        data = self.status()
        self.assertEqual(data['state'], 'yellow')
        self.assertEqual(data['post_compaction_input_tokens'], 112000)
        self.assertFalse(data['handoff_pending'])

    def test_five_independent_compactions_low_baseline(self):
        for number in range(5):
            self.append(*MARKERS, codex(0), codex(38000 + number))
        data = self.status()
        self.assertEqual(data['compaction_count'], 5)
        self.assertEqual(data['state'], 'red')
        self.assertIn('建议当前回合结束后交接', data['reasons'])
        self.assertEqual(data['context_state'], 'green')
        self.assertEqual(self.status(trigger_type='early_stop')['state'], 'red')
        self.path.write_bytes(b'')
        self.append(codex(95000))
        self.monitor = HealthMonitor(state_dir=self.state_dir)
        recovered = self.status()
        self.assertEqual(recovered['state'], 'red')
        self.assertTrue(recovered['count_incomplete'])
        self.assertEqual(recovered['compaction_count'], 5)

    def test_manual_actions_at_low_water(self):
        self.append(codex(60000))
        for trigger, title in [('phase_close', '阶段收尾交接'), ('early_stop', '提前止损交接')]:
            data = self.status(trigger_type=trigger)
            self.assertEqual(data['state'], 'green')
            self.assertEqual(data['trigger_type'], trigger)
            document, _ = render_handoff_markdown(next_title='项目 V2', trigger_type=trigger,
                health=data, excluded_attempts='旧路径超时，下一步检查配置', git_status={})
            self.assertIn('触发交接类型：' + title, document)
            self.assertIn('当前输入 60000', document)
            self.assertTrue(document.rstrip().endswith(takeover_instruction('项目 V2')))
            if trigger == 'early_stop':
                self.assertIn('\n### 已排除的方案、失败证据与下一步验证动作\n> 旧路径超时', document.split('## 3. ')[1])

    def test_append_partial_truncation_and_replacement(self):
        self.append(codex(60000), *MARKERS)
        offset = self.status()['byte_offset']
        with self.path.open('ab') as stream:
            stream.write(json.dumps(codex(42000)).encode())
        self.assertEqual(self.status()['byte_offset'], offset)
        with self.path.open('ab') as stream:
            stream.write(b'\n')
        self.assertEqual(self.status()['post_compaction_input_tokens'], 42000)
        self.assertEqual(self.status()['byte_offset'], self.path.stat().st_size)
        self.path.write_bytes(b'')
        self.append(codex(70000))
        self.assertEqual(self.status()['compaction_count'], 1)
        self.assertTrue(self.status()['count_incomplete'])
        replacement = self.path.with_suffix('.new')
        replacement.write_bytes(json.dumps(codex(80000)).encode() + b'\n')
        replacement.replace(self.path)
        self.assertEqual(self.status()['current_input_tokens'], 80000)

    def test_cache_accounting(self):
        self.append(*[codex(60000, 57000)] * 9)
        data = self.status()
        self.assertEqual(len(data['recent_cache_rounds']), 6)
        self.assertEqual(data['cache_averages'], dict(total_input=60000, cached_input=57000,
            uncached_input=3000, cache_hit_pct=95))
        self.path.write_bytes(b'')
        self.append({'type': 'PLANNER_RESPONSE', 'input_tokens': 3000, 'cache_read_tokens': 57000})
    def test_literal_context_summary_mentions_do_not_false_trigger(self):
        self.append(
            {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '请保留 <CONTEXT_SUMMARY> 摘要'}},
            {'type': 'response_item', 'payload': {'type': 'function_call_output', 'output': '<CONTEXT_SUMMARY>fixture</CONTEXT_SUMMARY>'}},
            codex(295000, 165000),
        )
        data = self.status()
        self.assertEqual(data['compaction_count'], 0)
        self.assertEqual(data['state'], 'yellow')
        self.assertIsNone(data['post_compaction_input_tokens'])
        self.path.write_bytes(b'')
        self.append(
            {'type': 'GENERIC', 'content': '<CONTEXT_SUMMARY>tool output</CONTEXT_SUMMARY>'},
            {'type': 'USER_INPUT', 'content': '解析 <CONTEXT_SUMMARY> 字段'},
            {'type': 'PLANNER_RESPONSE', 'input_tokens': 3000, 'cache_read_tokens': 295000, 'content': '已支持 <CONTEXT_SUMMARY>'},
        )


    def test_only_completed_operations_and_fresh_baseline(self):
        self.append(codex(295000),
                    {'type': 'compaction_started', 'operation_id': 'one'},
                    {'type': 'compaction_completed', 'status': 'failed', 'operation_id': 'one'},
                    {'type': 'response_item', 'payload': {'text': '<CONTEXT_SUMMARY>evidence only'}},
                    {'type': 'compaction_completed', 'operation_id': 'two'},
                    codex(295000), codex(0))
        waiting = self.status()
        self.assertEqual(waiting['compaction_count'], 1)
        self.assertTrue(waiting['awaiting_post_compaction'])
        self.assertIsNone(waiting['context_ratio'])
        self.append(codex(42000), {'type': 'compaction_completed', 'operation_id': 'two'})
        self.assertEqual(self.status()['post_compaction_input_tokens'], 42000)
        self.assertEqual(self.status()['compaction_count'], 1)


    def test_explicit_defer_stays_red_after_restart(self):
        self.append(codex(60000))
        self.monitor.defer_handoff(self.path, 'codex')
        self.monitor = HealthMonitor(state_dir=self.state_dir)
        data = self.status()
        self.assertEqual(data['state'], 'red')
        self.assertEqual(data['compaction_count'], 0)
        self.assertIn('已标记待交接', data['reasons'])
        self.assertTrue(data['manual_pending'])
        self.monitor.defer_handoff(self.path, 'codex', enabled=False)
        self.assertEqual(self.status()['state'], 'green')
        self.assertFalse(self.status()['manual_pending'])

    def test_trend_preserves_latest_reading_with_many_compactions(self):
        trend, marks = _downsample_trend(list(range(100)), list(range(1, 99)))
        self.assertEqual((len(trend), trend[0], trend[-1]), (64, 0, 99))
        self.assertTrue(all(0 <= index < len(trend) for index in marks))

    def test_rich_breakdown_and_trend_with_compaction_markers(self):
        self.append(
            {'type': 'session_meta', 'payload': {'base_instructions': {'text': 'S' * 4000}}},
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.2-astra', 'effort': 'high'}},
            {'type': 'event_msg', 'payload': {'type': 'task_started'}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'developer', 'content': 'skill instructions ' + 'K' * 3000}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': 'U' * 5000}},
            {'type': 'response_item', 'payload': {'type': 'function_call', 'call_id': 'c1', 'namespace': 'mcp_demo', 'name': 'query', 'arguments': '{}'}},
            {'type': 'response_item', 'payload': {'type': 'function_call_output', 'call_id': 'c1', 'output': 'M' * 2000}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed'}},
            codex(180000, 150000),
            {'type': 'event_msg', 'payload': {'type': 'context_compacted', 'message': 'summary'}},
            {'type': 'event_msg', 'payload': {'type': 'task_started'}},
            {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': 'A' * 6000}},
            {'type': 'response_item', 'payload': {'type': 'custom_tool_call_output', 'output': 'T' * 12000}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed'}},
            codex(60000, 54000),
            codex(90000, 81000),
        )
        data = self.status()
        self.assertEqual(data['model'], 'gpt-6.2-astra')
        self.assertEqual(data['reasoning_effort'], 'high')
        self.assertEqual(data['turn_count'], 2)
        self.assertEqual(data['step_count'], 2)
        self.assertEqual(data['request_count'], 3)
        self.assertEqual(data['context_trend'], [180000, 60000, 90000])
        self.assertEqual(data['compaction_markers'], [1])
        keys = {item['key'] for item in data['context_breakdown']}
        # Post-compaction retains base system & skills plus new messages/tools/summary; old MCP dropped.
        self.assertTrue({'builtin_tools', 'messages', 'system_prompt', 'skills_plugins', 'compaction_summary'}.issubset(keys))
        self.assertNotIn('mcp_tools', keys)
        self.assertEqual(data['context_breakdown'][0]['key'], 'builtin_tools')
