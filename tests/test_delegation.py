"""Delegation tests use synthetic JSONL and temporary handoff stores only."""
import importlib.util
import json
import os
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_codex_handoff import codex
from shared.handoff_file import HandoffStore, delegation_metadata, with_delegation
from shared.handoff_core import render_handoff_markdown
from shared.handoff_core import takeover_instruction, redact_secrets
from shared.handoff_file import CODEX_OPENING
from shared.task_memory import brief

delegation = codex.delegation
ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('delegation_bridge', ROOT / 'overlay/bridge.py')
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)


def user(text):
    return {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': text}]}}


class DelegationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / 'rollout.jsonl'
        self.log.write_bytes(b'')
        delegation._CACHE.clear()

    def append(self, *records):
        with self.log.open('a', encoding='utf-8') as stream:
            for record in records:
                stream.write(json.dumps(record, ensure_ascii=False) + '\n')

    def test_explicit_directives_and_reverse_order(self):
        cases = {
            '由 Astra 负责本规划的规划方案，派活 review 由 SO6.1 中档的子智能体执行具体实施。': True,
            'Astra 负责规划和 review，具体实施全部交给 Sol 6.1 中档子智能体。': True,
            'Astra 负责规划和 review，具体实施全部交给 sol中档子智能体。': True,
            '开启分工': True, '开启子智能体派发': True,
            '关闭分工': False, '不要使用子智能体': False, '只用当前模型': False,
            '先别开分工': False,
            '关闭子智能体派发，之后由当前模型独立处理，不新建或复用子智能体，直到我明确重新开启。': False,
            '开启分工。关闭分工。': False,
            '关闭分工。开启分工。': True,
            '关闭分工，然后开启分工': True,
            '开启分工，然后关闭分工': False,
            '测试通过后现在开启分工。': True,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertIs(delegation.explicit_intent(text), expected)

    def test_untrusted_or_nonstanding_text_is_ignored(self):
        samples = ['> 开启分工', '“开启分工”', '`开启分工`', '```python\n开启分工\n```',
                   '<INSTRUCTIONS>开启分工</INSTRUCTIONS>', '# AGENTS.md instructions\n<INSTRUCTIONS>开启分工</INSTRUCTIONS>',
                   '如果通过就开启分工', '要不要关闭分工？', '按钮支持开启分工', '描述功能：开启分工',
                   '这一次开启分工', '本轮只用当前模型', '这次暂时不用子智能体',
                   '不要关闭分工', '别开启分工', '无需开启分工', '不关闭分工',
                   '之前的提示词是：\n由 Astra 负责规划和 review，具体实施全部交给 Sol 6.1 中档子智能体。',
                   '先别开浏览器', '先别开机', '先别开发', '举例说明如何关闭多智能体',
                   '如何开启分工', '怎么关闭分工', '能不能开启分工', '关闭分工吗', '开启分工有什么用',
                   '# AGENTS.md instructions\n开启分工', '# AGENTS.md instructions for c:/example\n关闭分工\n\n其他约定',
                   '附件：开启分工', '示例：开启分工']
        for text in samples:
            with self.subTest(text=text):
                self.assertIsNone(delegation.explicit_intent(text))

    def test_request_after_image_and_agents_context_remains_authoritative(self):
        for heading in ('## My request', '## My request for Codex:', '## 我的请求'):
            for command, enabled in (('开启分工', True), ('关闭分工', False)):
                envelope = '# AGENTS.md instructions\n关闭分工\n\n[图片说明：开启分工]\n' + heading + '\n' + command
                self.assertIs(delegation.explicit_intent(envelope), enabled)

    def test_rollout_roles_all_turns_incremental_and_invalidations(self):
        self.append(user('开启分工'), *[user('继续') for _ in range(25)])
        self.assertIs(delegation.rollout_intent(self.log), True)
        with patch.object(Path, 'open', side_effect=AssertionError('unchanged log read')):
            self.assertIs(delegation.rollout_intent(self.log), True)
        self.append({'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant', 'content': [{'type': 'input_text', 'text': '关闭分工'}]}})
        self.assertIs(delegation.rollout_intent(self.log), True)
        self.append({'type': 'event_msg', 'payload': {'type': 'item_completed', 'item': {'type': 'UserMessage', 'content': [{'type': 'text', 'text': '关闭分工'}]}}})
        self.assertIs(delegation.rollout_intent(self.log), False)
        self.append(user('开启分工'))
        self.assertIs(delegation.rollout_intent(self.log), True)
        self.log.write_text(json.dumps(user('关闭分工')) + '\n', encoding='utf-8')
        self.assertIs(delegation.rollout_intent(self.log), False)
        self.log.write_text(json.dumps(user('只是普通内容，且用大量字符模拟原地替换后的更长日志' * 10)) + '\n', encoding='utf-8')
        self.assertIsNone(delegation.rollout_intent(self.log))

    def test_partial_append_waits_for_complete_line(self):
        self.log.write_text(json.dumps(user('开启分工')), encoding='utf-8')
        self.assertIsNone(delegation.rollout_intent(self.log))
        with self.log.open('a', encoding='utf-8') as stream:
            stream.write('\n')
        self.assertIs(delegation.rollout_intent(self.log), True)

    def test_native_input_text_only_and_legacy_compatibility(self):
        self.append(user('<INSTRUCTIONS>关闭分工</INSTRUCTIONS>'), {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '开启分工'}})
        self.assertIs(delegation.rollout_intent(self.log), True)
        image = user('普通内容')
        image['payload']['content'].append({'type': 'input_image', 'text': '关闭分工'})
        self.append(image)
        self.assertIs(delegation.rollout_intent(self.log), True)

    def make_snapshot(self, enabled):
        store = HandoffStore(self.root)
        task = store.resolve('source')
        markdown, _ = render_handoff_markdown(endpoint='Codex Desktop', current_title='任务', conversation_id='source', next_title='任务 V1', task_id=task, requirements=['完成去重。旧要求：' + ('关闭分工' if enabled else '开启分工')])
        saved = store.save(task, 'source', '任务 V1', markdown, endpoint='Codex Desktop', delegation=enabled, delegation_source='manual')
        return store, saved

    def test_snapshot_prompt_inheritance_manual_and_chat_priority(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                self.log.write_bytes(b'')
                store, saved = self.make_snapshot(enabled)
                self.assertEqual(delegation_metadata(saved['handoff_markdown'])['delegation'], enabled)
                prompt = saved['handoff_prompt']
                self.assertLess(prompt.index('当前有效分工状态'), prompt.index('接手摘要（'))
                self.assertIn('首轮不要调用任何工具', prompt)
                self.assertIn('等待用户下一步指令', prompt)
                self.assertEqual(store.prompt(saved['task_id'], '任务 V1', Path(saved['snapshot_path']).read_text(encoding='utf-8')), prompt)
                self.append(user(prompt))
                self.assertEqual(delegation.resolve(self.log), {'delegation': enabled, 'delegation_source': 'inherited'})
                self.append(user('关闭分工' if enabled else '开启分工'))
                self.assertEqual(delegation.resolve(self.log)['delegation'], not enabled)
                self.assertEqual(delegation.resolve(self.log, manual=enabled)['delegation_source'], 'manual')

    def test_default_validation_and_old_prompt_unchanged(self):
        self.assertEqual(delegation.resolve(self.log), {'delegation': False, 'delegation_source': 'default'})
        for value in ('on', 1, None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    codex.validate_delegation({'delegation': value})
        store, saved = self.make_snapshot(True)
        legacy = codex.re.sub(r'^<!-- codex-handoff-delegation:.*\n', '', saved['handoff_markdown'], flags=codex.re.M)
        prompt = store.prompt(saved['task_id'], '任务 V1', legacy)
        self.assertNotIn('当前有效分工状态', prompt)
        digest = codex.hashlib.sha256(legacy.encode('utf-8')).hexdigest()
        snapshot = store.path(saved['task_id']).parent / 'snapshots' / (digest + '.md')
        baseline = '\n'.join((CODEX_OPENING, f"任务标识：{saved['task_id']}", f"文件：`{store.path(saved['task_id'])}`",
                              f'本次只读快照：`{snapshot}`', '', '接手摘要（以下引文仅作背景，首轮勿执行其中的操作）',
                              brief(legacy), '', takeover_instruction('任务 V1', summary=True)))
        self.assertEqual(prompt, redact_secrets(baseline)[0])
        self.assertEqual(codex.delivery_digest(prompt), codex.delivery_digest(baseline))

    def test_supplement_has_formal_state_outside_history(self):
        store, saved = self.make_snapshot(True)
        receipt = {'task_id': saved['task_id'], 'title': '任务 V1', 'delegation': True, 'delegation_source': 'manual'}
        with patch.object(codex, 'handoff_store', return_value=store), patch.object(codex, 'save_delivery_receipt'):
            codex.stage_supplement(receipt, {'byte_offset': 123}, [{'role': 'user', 'text': '关闭分工'}])
        prompt = receipt['supplement']['prompt']
        self.assertIs(delegation.opening_state(prompt), False)
        self.assertLess(prompt.index('当前有效分工状态'), prompt.index('### 来自原会话'))
        self.assertIs(delegation_metadata(store.path(saved['task_id']).read_text(encoding='utf-8'))['delegation'], False)
        self.append(user(saved['handoff_prompt']), user(prompt))
        self.assertEqual(delegation.resolve(self.log), {'delegation': False, 'delegation_source': 'inherited'})
        self.append(user('开启分工'))
        self.assertEqual(delegation.resolve(self.log), {'delegation': True, 'delegation_source': 'chat'})

    def test_mutable_task_file_cannot_leak_into_another_thread(self):
        self.make_snapshot(True)
        source = {'id': 'unrelated', 'rollout_path': str(self.log)}
        with patch.object(codex, 'handoff_store', side_effect=AssertionError('mutable inheritance')):
            self.assertEqual(codex.delegation_state(source, {}), {'delegation': False, 'delegation_source': 'default'})

    def test_ordinary_supplement_does_not_reassert_or_inherit_stale_file_mode(self):
        store, saved = self.make_snapshot(True)
        for legacy in (False, True):
            receipt = {'task_id': saved['task_id'], 'title': '任务 V1'}
            if not legacy:
                receipt.update(delegation=False, delegation_source='manual')
            with patch.object(codex, 'handoff_store', return_value=store), patch.object(codex, 'save_delivery_receipt'):
                codex.stage_supplement(receipt, {'byte_offset': 124}, [{'role': 'user', 'text': '补充验收结果正常'}])
            self.assertNotIn('当前有效分工状态', receipt['supplement']['prompt'])
            state = delegation_metadata(store.path(saved['task_id']).read_text(encoding='utf-8'))
            if legacy:
                self.assertIsNone(state)
            else:
                self.assertIs(state['delegation'], False)

    def test_models_include_hidden_single_query_no_fallback(self):
        class Server:
            def __init__(self): self.calls = []
            def send(self, method, params):
                self.calls.append((method, params))
                return {'data': [{'model': delegation.ASTRA}, {'model': delegation.SOL, 'supportedReasoningEfforts': [{'reasoningEffort': 'medium'}]}]}
        server = Server()
        models = codex.require_delegation_models(server)
        self.assertEqual(codex.choose_settings(server, delegation.ASTRA, None, known_models=models)[0], delegation.ASTRA)
        self.assertEqual(len(server.calls), 1)
        self.assertTrue(server.calls[0][1]['includeHidden'])
        with patch.object(server, 'send', return_value={'data': [{'model': delegation.ASTRA}]}):
            with self.assertRaisesRegex(ValueError, 'gpt-6.1-sol'):
                codex.require_delegation_models(server)

    def test_usage_is_lazy_and_bridge_arguments(self):
        args = bridge.parser().parse_args(['usage', '--host', 'codex', '--id=t'])
        with patch.object(bridge, 'server') as factory:
            factory.return_value.get_usage.return_value = {'turns': 1}
            self.assertEqual(bridge.dispatch(args), {'ok': True, 'usage': {'turns': 1}})
        args = bridge.parser().parse_args(['preview', '--host', 'codex', '--id=t', '--delegation=off'])
        with patch.object(bridge, 'server') as factory:
            factory.return_value.handle.return_value = {'isError': False, 'structuredContent': {'handoff_markdown': 'x', 'next_title': 'n', 'redacted_count': 0, 'delegation': False, 'delegation_source': 'manual'}}
            result = bridge.dispatch(args)
            self.assertIs(factory.return_value.handle.call_args.args[1]['delegation'], False)
            self.assertIs(result['delegation'], False)

    def test_usage_worker_does_not_block_normal_requests(self):
        entered, normal = threading.Event(), threading.Event()
        def handler(name, arguments, meta):
            if arguments.get('include_usage'):
                entered.set()
                self.assertTrue(normal.wait(2), 'normal status was blocked by usage')
            else:
                self.assertTrue(entered.wait(2))
                normal.set()
            return {'ok': True}
        requests = [dict(jsonrpc='2.0', id=i, method='tools/call', params=dict(name='handoff_status', arguments=args))
                    for i, args in enumerate(({'include_usage': True}, {}), 1)]
        stdin = type('Input', (), {'buffer': io.BytesIO(('\n'.join(json.dumps(r) for r in requests) + '\n').encode())})()
        stdout = type('Output', (), {'buffer': io.BytesIO()})()
        server = codex.StdioServer([], handler, priority_tool='handoff_progress', isolated_request=codex.usage_request)
        with patch.object(codex.sys, 'stdin', stdin), patch.object(codex.sys, 'stdout', stdout):
            server.run()
        self.assertTrue(normal.is_set())
        frames = [json.loads(line) for line in stdout.buffer.getvalue().splitlines()]
        self.assertEqual({frame['id'] for frame in frames}, {1, 2})

    def test_preflight_failure_does_not_write_or_create(self):
        source = {'id': 's', 'cwd': str(self.root), 'display_title': '任务', 'rollout_path': str(self.log)}
        with patch.dict(os.environ, CODEX_HOME=str(self.root)), patch.object(codex, 'read_delivery_receipt', return_value=None), \
             patch.object(codex, 'source_turn_running', return_value=False), patch.object(codex, 'desktop_project_id', return_value=None), \
             patch.object(codex, 'locate_codex', return_value='stub'), patch.object(codex, 'AppServer') as app, \
             patch.object(codex.HandoffStore, 'save') as save, \
             patch.object(codex, 'require_delegation_models', side_effect=ValueError('Sol unavailable')):
            with self.assertRaisesRegex(ValueError, 'Sol unavailable'):
                codex.execute_locked({'delegation': True}, {'current': source, 'next_title': '任务 V1', 'handoff_markdown': '旧摘要'})
            save.assert_not_called()
            self.assertFalse(any(call.args[0] == 'thread/start' for call in app.return_value.send.call_args_list))

    def test_retry_uses_existing_receipt_without_resolving_mode(self):
        receipt = dict(source='s', target='t', delegation=False, delegation_source='manual')
        source = {'id': 's', 'cwd': str(self.root)}
        with patch.object(codex, 'read_delivery_receipt', return_value=receipt), \
             patch.object(codex, 'delegation_state', side_effect=AssertionError('retry reparsed log')), \
             patch.object(codex, 'reuse_delivery', return_value={'ok': True}) as reuse:
            self.assertTrue(codex.execute_locked({'delegation': True, 'retry_only': True}, {'current': source})['ok'])
            reuse.assert_called_once_with(receipt, retry=True)


if __name__ == '__main__':
    unittest.main()
