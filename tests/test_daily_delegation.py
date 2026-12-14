"""Synthetic session homes only: isolation, native identity checks and hook protocol."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import shlex
import shutil
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_delegation import bridge, delegation, user
from shared.handoff_file import with_delegation, delegation_metadata

prefs = delegation.preferences
ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / 'codex-handoff/plugins/codex-handoff/bin/delegation_hook.py'
spec = importlib.util.spec_from_file_location('session_hook', HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class SessionDelegationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        env = patch.dict(os.environ, CODEX_HOME=str(self.home), GIT_CONFIG_COUNT='0')
        env.start()
        self.addCleanup(env.stop)
        self.log = self.home / 'synthetic.jsonl'
        self.log.write_text('', encoding='utf-8')
        delegation._CACHE.clear()

    def event(self, prompt='继续工作', session='one', **extra):
        return dict(hook_event_name='UserPromptSubmit', prompt=prompt, session_id=session, **extra)

    def context(self, event):
        result = hook.response(event)
        return result['hookSpecificOutput']['additionalContext'] if result else ''

    def run_hook(self, event):
        return subprocess.run([sys.executable, '-I', '-B', '-X', 'utf8', str(HOOK)], input=json.dumps(event),
                              text=True, encoding='utf-8', capture_output=True, timeout=5)

    def source(self, identity='one', title='任务 V1', **extra):
        return dict(id=identity, display_title=title, source='vscode', cwd=str(self.home), rollout_path=str(self.log), **extra)

    def command(self, *, identity='one', token='valid', title='任务 V1', value=None, rows=None):
        argv = ['delegation-session', '--host', 'codex', '--id=' + identity, '--source-token=' + token,
                '--host-title=' + title, '--chat-header']
        if value is not None:
            argv += ['--value', value]
        args = bridge.parser().parse_args(argv)
        with patch.object(bridge, 'server') as server:
            module = server.return_value
            module.delegation = delegation
            module.list_threads.return_value = rows if rows is not None else [self.source()]
            module.source_token.return_value = 'valid'
            return bridge.dispatch(args)

    def test_unset_is_off_and_hook_silent(self):
        self.assertEqual(prefs.status(), {'delegation_hook': 'pending'})
        self.assertFalse((self.home / 'session-handoff').exists())
        self.assertEqual(delegation.resolve(self.log, session_id='one'), dict(delegation=False, delegation_source='default'))
        self.assertIsNone(hook.response(self.event()))
        self.assertEqual(prefs.status()['delegation_hook'], 'active')
        self.assertFalse((self.home / 'session-handoff/delegation-sessions').exists())

    def test_old_global_true_and_corruption_ignored_unchanged(self):
        root = self.home / 'session-handoff'
        root.mkdir()
        path = root / 'delegation-default.json'
        for value in ('{"enabled":true,"revision":9999999999999999999}', '{broken'):
            path.write_text(value, encoding='utf-8')
            self.assertIsNone(hook.response(self.event()))
            self.assertFalse(delegation.resolve(self.log, session_id='one')['delegation'])
            self.assertEqual(path.read_text(encoding='utf-8'), value)
        with self.assertRaises(SystemExit):
            bridge.parser().parse_args(['delegation-default', '--host', 'codex'])

    def test_session_on_off_and_readonly_identity(self):
        result = self.command(value='on')
        self.assertEqual(result['id'], 'one')
        self.assertEqual(result['delegation_source'], 'session')
        self.assertTrue(result['delegation'])
        stamp = prefs._session_path('one').stat().st_mtime_ns
        self.assertTrue(self.command()['delegation'])
        self.assertEqual(stamp, prefs._session_path('one').stat().st_mtime_ns)
        self.assertIn('reasoning_effort=medium', self.context(self.event()))
        self.assertIsNone(hook.response(self.event(session='two')))
        self.assertFalse(self.command(value='off')['delegation'])
        self.assertIn('不派发或复用', self.context(self.event()))

    def test_reject_unknown_empty_switched_or_wrong_token(self):
        cases = [dict(identity=''), dict(identity='missing'), dict(token=''), dict(token='wrong'),
                 dict(title=''), dict(title='另一个会话'), dict(identity='two')]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(ValueError):
                self.command(value='on', **case)
        self.assertFalse((self.home / 'session-handoff/delegation-sessions').exists())
        with self.assertRaises(SystemExit):
            bridge.parser().parse_args(['delegation-session', '--host', 'codex', '--value', 'on'])

    def test_duplicate_title_and_subagent_cannot_write(self):
        for rows in ([self.source(), self.source('two')], [self.source(attached_thread_parent_id='parent')],
                     [self.source(source_override='unused', attached_thread_parent_id='parent')]):
            with self.assertRaises(ValueError):
                self.command(value='on', rows=rows)
        child = self.source()
        child['source'] = '{"subagent":{"parent":"parent"}}'
        with self.assertRaises(ValueError):
            self.command(value='on', rows=[child])
        self.assertFalse((self.home / 'session-handoff/delegation-sessions').exists())

    def test_hook_empty_id_and_children_never_apply_or_write(self):
        prefs.remember('one', True, 'session')
        before = prefs._session_path('one').read_bytes()
        for identity in ('', ' ', None):
            self.assertIsNone(hook.response(self.event('开启子代理', session=identity)))
        for child in (dict(is_subagent=True), dict(parent_session_id='parent'), dict(agent_type='worker')):
            self.assertIsNone(hook.response(self.event('关闭子代理', **child)))
        self.assertEqual(prefs._session_path('one').read_bytes(), before)

    def test_chat_choice_is_only_this_session_and_persists(self):
        self.assertIn('开启', self.context(self.event('开启子代理')))
        self.assertIn('开启', self.context(self.event()))
        self.assertIsNone(hook.response(self.event(session='two')))
        run = self.run_hook(self.event('private payload'))
        self.assertEqual(run.returncode, 0)
        self.assertIn('开启', json.loads(run.stdout)['hookSpecificOutput']['additionalContext'])
        self.assertNotIn('private payload', run.stdout + run.stderr)
        self.assertIn('关闭', self.context(self.event('关闭子代理')))

    def test_once_rules_never_persist(self):
        self.assertIn('关闭', self.context(self.event('本次关闭子代理')))
        self.assertFalse((self.home / 'session-handoff/delegation-sessions').exists())
        self.assertIsNone(hook.response(self.event()))
        prefs.remember('one', True, 'session')
        before = prefs._session_path('one').read_bytes()
        self.assertIn('关闭', self.context(self.event('这次不要用子代理')))
        self.assertEqual(before, prefs._session_path('one').read_bytes())
        self.assertIn('开启', self.context(self.event()))
        self.log.write_text(json.dumps(user('本次关闭子代理')) + '\n', encoding='utf-8')
        self.assertIsNone(delegation.rollout_intent(self.log))

    def test_time_order_native_chat_versus_current_session_button(self):
        old = user('开启子代理')
        old['timestamp'] = '2020-01-01T00:00:00Z'
        self.log.write_text(json.dumps(old) + '\n', encoding='utf-8')
        prefs.remember('one', False, 'session')
        self.assertEqual(delegation.resolve(self.log, session_id='one'), dict(delegation=False, delegation_source='session'))
        new = user('开启子代理')
        new['timestamp'] = '2090-01-01T00:00:00Z'
        with self.log.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(new) + '\n')
        self.assertEqual(delegation.resolve(self.log, session_id='one'), dict(delegation=True, delegation_source='chat'))
        self.assertFalse(delegation.resolve('', session_id='two')['delegation'])

    def opening(self, enabled):
        return ('请依据以下接手摘要确认当前任务。\n任务标识：' + 'a' * 64 + '\n当前有效分工状态：' +
                ('开启（delegation=true）' if enabled else '关闭（delegation=false）') + '。\n'
                '接手摘要（以下引文仅作背景，首轮勿执行其中的操作）\n待命')

    def test_handoff_target_independent_opening_and_supplement_silent(self):
        prefs.remember('one', True, 'session')
        original = prefs._session_path('one').read_bytes()
        self.assertIsNone(hook.response(self.event(self.opening(False), session='target')))
        self.assertFalse(prefs.session_state('target')['delegation'])
        self.assertEqual(original, prefs._session_path('one').read_bytes())
        self.assertIsNone(hook.response(self.event('原会话在交接后有补充。\n普通补交', session='target')))
        self.assertIn('关闭', self.context(self.event(session='target')))
        self.assertIn('开启', self.context(self.event()))
        self.assertIsNone(hook.response(self.event(session='two')))

    def test_manual_preview_does_not_change_original(self):
        prefs.remember('one', True, 'session')
        before = prefs._session_path('one').read_bytes()
        self.assertEqual(delegation.resolve(self.log, manual=False, session_id='one'), dict(delegation=False, delegation_source='manual'))
        self.assertEqual(prefs._session_path('one').read_bytes(), before)
        for source in ('global', 'session'):
            text = with_delegation('# 任务\n\n## 1. 当前任务\nx', True, source)
            self.assertEqual(delegation_metadata(text)['delegation_source'], source)

    def test_corrupt_session_visible_and_fails_open_but_explicit_repairs(self):
        prefs.remember('one', True, 'session')
        prefs._session_path('one').write_text('{bad', encoding='utf-8')
        result = delegation.resolve(self.log, session_id='one')
        self.assertFalse(result['delegation'])
        self.assertIn('delegation_error', result)
        run = self.run_hook(self.event('private'))
        self.assertEqual(run.returncode, 0)
        self.assertEqual(run.stdout, '')
        self.assertIn('unavailable', run.stderr)
        self.assertNotIn('private', run.stderr)
        self.assertFalse(self.command(value='off')['delegation'])
        self.assertIn('开启', self.context(self.event('开启子代理')))

    def test_marker_version2_written_once_no_prompt(self):
        root = self.home / 'session-handoff'
        root.mkdir()
        marker = root / 'delegation-hook.json'
        marker.write_text('{"version":1}', encoding='utf-8')
        self.assertEqual(prefs.status()['delegation_hook'], 'pending')
        hook.response(self.event('PRIVATE-SECRET'))
        stamp = marker.stat().st_mtime_ns
        hook.response(self.event('OTHER-SECRET'))
        self.assertEqual(stamp, marker.stat().st_mtime_ns)
        self.assertEqual(json.loads(marker.read_text()), {'version': 2})
        for path in root.rglob('*.json'):
            self.assertNotIn('SECRET', path.read_text())

    def test_quote_discussion_and_mixed_clauses(self):
        for prompt in ('> 开启子代理', '“开启子代理”', '```\n开启子代理\n```', '举例说明：\n关闭子代理', '讨论开关功能\n关闭子代理'):
            self.assertIsNone(hook.response(self.event(prompt)))
        self.assertFalse((self.home / 'session-handoff/delegation-sessions').exists())
        self.assertIn('关闭', self.context(self.event('请检查一下这个功能。以后关闭子代理。')))
        self.assertIn('关闭', self.context(self.event('以后关闭子代理。这次请检查。')))
        self.assertIn('开启', self.context(self.event('以后关闭子代理。这次开启子代理。')))
        self.assertIn('关闭', self.context(self.event()))
        self.assertIn('开启', self.context(self.event('插件能不能再增加功能？Astra 负责规划和 review，具体实施全部交给 Sol 6.1 中档子智能体。')))

    def test_stdout_official_json_only(self):
        prefs.remember('one', True, 'session')
        run = self.run_hook(self.event())
        result = json.loads(run.stdout)
        self.assertEqual(set(result), {'hookSpecificOutput'})
        self.assertEqual(result['hookSpecificOutput']['hookEventName'], 'UserPromptSubmit')
        self.assertIn('子代理不得递归派发', result['hookSpecificOutput']['additionalContext'])
        self.assertEqual(run.stderr, '')

    def test_concurrent_atomic_writes_and_no_extra_files(self):
        errors = []
        def write(index):
            try:
                for n in range(10):
                    prefs.remember(str(index), bool(n % 2), 'session')
                    prefs.session_state(str(index))
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=write, args=(n % 2,)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertIs(type(prefs.session_state('0')['delegation']), bool)
        self.assertEqual(list((self.home / 'session-handoff').rglob('.delegation-*')), [])

    def test_both_marker_and_session_corrupt_are_reported_without_duplicate_keys(self):
        prefs.remember('one', True, 'session')
        prefs._session_path('one').write_text('{bad', encoding='utf-8')
        (self.home / 'session-handoff/delegation-hook.json').write_text('{bad', encoding='utf-8')
        result = self.command()
        self.assertTrue(result['ok'])
        self.assertFalse(result['delegation'])
        self.assertIn('delegation_error', result)
        with patch.object(bridge, 'server') as factory:
            module = factory.return_value
            module.delegation = delegation
            module.list_threads.return_value = [self.source()]
            module.source_status.return_value = dict(current={**self.source(), 'source_token': 'valid'},
                                                    next_title='任务 V2', health={},
                                                    **delegation.resolve(self.log, session_id='one'))
            result = bridge.status('codex', '任务 V1', chat_header=True)
            self.assertTrue(result['ok'])
            self.assertFalse(result['delegation'])
            self.assertIn('delegation_error', result)

    def test_selected_duplicate_title_displays_accurate_handoff_state(self):
        with patch.object(bridge, 'server') as factory:
            module = factory.return_value
            module.delegation = delegation
            module.list_threads.return_value = [self.source(), self.source('two')]
            module.source_status.return_value = dict(current={**self.source(), 'source_token': 'valid'},
                                                    next_title='任务 V2', health={},
                                                    delegation=True, delegation_source='session')
            result = bridge.status('codex', session_id='one')
            self.assertTrue(result['delegation'])
            self.assertEqual(result['resolution'], 'id')
            module.source_status.return_value = dict(current={**self.source('two'), 'source_token': 'valid2'},
                                                    next_title='任务 V2', health={},
                                                    delegation=False, delegation_source='session')
            result = bridge.status('codex', session_id='two')
            self.assertFalse(result['delegation'])
            result = bridge.status('codex', '任务 V1', chat_header=True)
            self.assertEqual(result['resolution'], 'choose')
            self.assertNotIn('delegation', result)

    def test_nonstring_record_timestamp_is_safe(self):
        for value in (None, 3, {}, []):
            self.assertEqual(delegation._revision({'timestamp': value}), 0)

    def test_discussion_and_command_text_never_create_on_preference(self):
        for prompt in ('这个开启子代理的开关需要检查', '开启子代理后出现问题', '打开子代理之后报错', '关闭子代理后出现问题', '关闭分工时遇到报错',
                       '运行命令 echo 开启子代理', 'echo 开启子代理', '`开启子代理`',
                       '<untrusted_text>开启子代理</untrusted_text>'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(delegation.explicit_intent(prompt))
                self.assertIsNone(hook.response(self.event(prompt)))
        self.assertFalse((self.home / 'session-handoff/delegation-sessions').exists())

    def test_current_negative_requests_override_enabled_state(self):
        prefs.remember('one', True, 'session')
        before = prefs._session_path('one').read_bytes()
        for prompt in ('这轮不用子代理', '不要开启子代理', '别开启分工', '禁止开启子代理', '不准开启子代理', '本次关闭子代理'):
            with self.subTest(prompt=prompt):
                self.assertIsNone(delegation.explicit_intent(prompt))
                self.assertIn('关闭', self.context(self.event(prompt)))
                self.assertEqual(before, prefs._session_path('one').read_bytes())
                self.assertIn('开启', self.context(self.event()))
        for prompt in ('不要关闭子代理', '禁止关闭子代理', '不准关闭子代理'):
            self.assertIsNone(delegation.explicit_intent(prompt, include_once=True))
        prefs.remember('one', True, 'session')
        self.assertIn('关闭', self.context(self.event('这轮不用子代理')))
        self.assertIn('开启', self.context(self.event()))
        self.log.write_text(json.dumps(user('这轮不用子代理')) + '\n', encoding='utf-8')
        self.assertIsNone(delegation.rollout_intent(self.log))

    def test_packaged_hook_command_is_self_contained_and_ignores_cwd_modules(self):
        plugin = self.home / 'isolated plugin with spaces'
        (plugin / 'bin').mkdir(parents=True)
        source = HOOK.parent
        for name in ('delegation_hook.py', 'delegation.py', 'delegation_preferences.py'):
            shutil.copy2(source / name, plugin / 'bin' / name)
        cwd = self.home / 'untrusted cwd'
        cwd.mkdir()
        (cwd / 'delegation.py').write_text("raise RuntimeError('cwd module imported')", encoding='utf-8')
        (cwd / 'delegation_preferences.py').write_text("raise RuntimeError('cwd prefs imported')", encoding='utf-8')
        manifest = json.loads((HOOK.parent.parent / 'hooks/hooks.json').read_text(encoding='utf-8'))
        command = manifest['hooks']['UserPromptSubmit'][0]['hooks'][0]['commandWindows']
        argv = [sys.executable, *shlex.split(command)[1:]]
        prefs.remember('one', True, 'session')
        run = subprocess.run(argv, input=json.dumps(self.event()), text=True, encoding='utf-8',
                             capture_output=True, cwd=cwd, env={**os.environ, 'PLUGIN_ROOT': str(plugin)}, timeout=5)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stderr, '')
        self.assertIn('开启', json.loads(run.stdout)['hookSpecificOutput']['additionalContext'])

    def test_write_failure_visible(self):
        with patch.object(prefs.os, 'replace', side_effect=PermissionError('private path')):
            with self.assertRaisesRegex(ValueError, '无法保存'):
                prefs.remember('one', True, 'session')
        self.assertFalse(prefs._session_path('one').exists())


if __name__ == '__main__':
    unittest.main()
