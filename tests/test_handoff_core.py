import re
import tempfile
import unittest
from pathlib import Path
from shared.handoff_core import *
from shared.handoff_file import HandoffStore


class CoreTests(unittest.TestCase):
    def test_versions(self):
        for title, siblings, expected in [('项目', [], '项目 V1'), ('项目 V1', [], '项目 V2'), ('项目 v2', [], '项目 V3'), ('项目', ['项目 V1', '项目 V4'], '项目 V5'), ('  ', [], '未命名会话 V1'), (' a.b V2 ', ['axb V9'], 'a.b V3')]:
            with self.subTest(title=title): self.assertEqual(compute_next_version_title(title, siblings)[0], expected)

    def test_redaction(self):
        values = ['Bearer abc.def', 'sk-abcdef', 'sk-proj-abcdef', 'ghp_abcdef', 'gho_abcdef', 'github_pat_abcdef', 'AIzaabcdef', 'AKIA1234567890', 'ASIA1234567890', 'xoxb-123-abc', 'xoxa-abc', 'xoxp-abc', 'xoxr-abc', 'xoxs-abc', '-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----']
        values += [f'{key}="sensitive value"' for key in ['password', 'passwd', 'secret', 'api_key', 'apikey', 'access_token', 'refresh_token', 'csrf_token']]
        for value in values:
            with self.subTest(value=value):
                text, count = redact_secrets(value)
                self.assertIn('[REDACTED]', text)
                self.assertEqual(count, 1)
                self.assertNotIn('sensitive', text)

    def test_document(self):
        text, count = render_handoff_markdown(custom_note='password=abc')
        self.assertEqual(len(re.findall(r'^## [1-6]\. ', text, re.M)), 6)
        self.assertIn('最短路径优先，方案过重先反馈', text)
        self.assertIn('请先用 5 行以内简明确认', text)
        self.assertEqual(count, 1)

    def test_task_file_reuses_lineage_and_keeps_active_requirements(self):
        with tempfile.TemporaryDirectory() as directory:
            store = HandoffStore(directory)
            first = store.resolve('original-chat')
            unrelated = store.resolve('unrelated-chat')
            self.assertNotEqual(first, unrelated)
            original, _ = render_handoff_markdown(task_id=first, requirements=['很早定下的验收红线', 'Cookie: private-session'],
                                                  progress='旧阻塞：等待配置', git_status={'head': 'abc123'})
            saved = store.save(first, 'original-chat', '同名任务 V1', original)
            store.bind('target-chat', first)
            store.save(unrelated, 'unrelated-chat', '同名任务 V1', '另一条任务的要求')
            second = store.resolve('target-chat')
            self.assertEqual(second, first)
            updated, _ = render_handoff_markdown(task_id=second, requirements=['新增一条验收'],
                turns=[{'role': 'assistant', 'text': '配置已修复，测试已通过'}], previous=store.previous_sections(second),
                git_status={'head': 'def456'})
            saved_again = store.save(second, 'target-chat', '同名任务 V2', updated)
            self.assertEqual(saved_again['handoff_path'], saved['handoff_path'])
            actual = Path(saved_again['handoff_path']).read_text(encoding='utf-8')
            for item in ('很早定下的验收红线', '新增一条验收', '配置已修复', '对应代码版本：def456'):
                self.assertIn(item, actual)
            for item in ('旧阻塞：等待配置', '另一条任务的要求', 'private-session'):
                self.assertNotIn(item, actual)
            self.assertEqual(re.findall(r'^## [1-6]\. (.+)$', actual, re.M), list(HEADINGS))
            self.assertEqual(len(list(store.path(first).parent.joinpath('history').glob('*.md'))), 1)
            self.assertIn('新增一条验收', saved_again['handoff_prompt'])
            self.assertEqual(store.resolve('pasted-chat', saved_again['handoff_prompt']), first)

    def test_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'AGENTS.md').write_text('原则', encoding='utf-8')
            self.assertIn('原则', collect_workspace_principles(directory))
            self.assertFalse(collect_git_status(directory)['is_git'])

    def test_git_categories(self):
        import subprocess
        with tempfile.TemporaryDirectory() as directory:
            def git(*args):
                result = subprocess.run(['git', '-C', directory, *args], capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr.decode(errors='replace'))
            git('init')
            git('config', 'user.name', 'Test')
            git('config', 'user.email', 'test@example.invalid')
            tracked = Path(directory, 'tracked.txt')
            tracked.write_text('initial')
            git('add', '.')
            git('commit', '-m', 'initial')
            tracked.write_text('staged')
            git('add', '.')
            tracked.write_text('unstaged')
            Path(directory, 'new.txt').write_text('untracked')
            data = collect_git_status(directory)
            self.assertTrue(data['is_git'])
            self.assertEqual(data['staged'], ['tracked.txt'])
            self.assertEqual(data['unstaged'], ['tracked.txt'])
            self.assertEqual(data['untracked'], ['new.txt'])
            self.assertIn('initial', data['commits'])
