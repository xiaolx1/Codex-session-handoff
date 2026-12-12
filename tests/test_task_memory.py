"""The Codex working copy, immutable snapshots and evidence serve different readers."""
import hashlib
import re
import tempfile
import unittest
from pathlib import Path

from shared.handoff_core import HEADINGS, render_handoff_markdown
from shared.handoff_file import HandoffStore, is_handoff_opening
from shared.task_memory import build_memory, evidence_digest, valid_document


class TaskMemoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = HandoffStore(temp.name)
        self.task = self.store.resolve('source')

    def render(self, requirements, replies=(), **kwargs):
        return render_handoff_markdown(
            endpoint='Codex Desktop', conversation_id='source', next_title='导出 V1', task_id=self.task,
            requirements=requirements, turns=[{'role': 'assistant', 'text': text} for text in replies],
            git_status={'head': 'dc3ba7e'}, previous=self.store.previous_sections(self.task), **kwargs)[0]

    def save(self, markdown, **extra):
        return self.store.save(self.task, 'source', '导出 V1', markdown, endpoint='Codex Desktop', **extra)

    def test_corrections_history_and_pause_across_three_versions(self):
        first = self.save(self.render(['导出 CSV，禁止修改原始数据。', '增加水印'], ['下一步核对列宽。']))
        previous = Path(first['snapshot_path']).read_bytes()
        self.store.bind('first-target', self.task)
        self.assertEqual(self.store.resolve('first-target'), self.task)
        second = self.save(self.render(['改为 XLSX', '取消增加水印', '暂停发布'], ['已保存本地版本。']))
        body = second['handoff_markdown']
        self.assertNotIn('导出 CSV', body)
        self.assertIn('导出 XLSX', body)
        self.assertIn('禁止修改原始数据', body)
        self.assertNotIn('\n增加水印\n', body)
        self.assertIn('暂停发布', self.store.previous_sections(self.task)[6])
        self.assertIn('导出 CSV', Path(second['evidence_path']).read_text(encoding='utf-8'))
        third = self.save(self.render(['恢复执行', '把 XLSX 改成 ODS'], ['下一步核对日期格式。']))
        self.assertIn('导出 ODS', third['handoff_markdown'])
        self.assertNotIn('暂停发布', third['handoff_markdown'])
        self.assertIn('核对日期格式', self.store.previous_sections(self.task)[6])
        self.assertEqual(len(list(self.store.path(self.task).parent.glob('history/*.md'))), 2)
        self.assertEqual(previous, Path(first['snapshot_path']).read_bytes())

    def test_reported_results_separate_from_plans_and_preserve_concrete_action(self):
        self.save(self.render(['保留现有合同'], ['采用方案 B，原因是 A 超时。', '本地测试已通过。下一步复核附件。']))
        self.save(self.render(['继续'], ['我接下来会运行性能测试。']))
        parts = self.store.previous_sections(self.task)
        results, pending = parts[5].split('### 待验证')
        self.assertIn('本地测试已通过', results)
        self.assertNotIn('性能测试', results)
        self.assertIn('性能测试', pending)
        self.assertIn('A 超时', parts[3])
        self.assertIn('性能测试', parts[6])
        self.save(self.render(['更新文案'], ['已完成文案修改。']))
        self.assertIn('性能测试', self.store.previous_sections(self.task)[6])

    def test_edited_body_is_authoritative_and_all_artifacts_are_redacted(self):
        raw = self.render(['显示原格式', 'api_key=first-value'])
        edited = '\n\n'.join(f'## {i}. {heading}\n校订内容 {i}\n' for i, heading in enumerate(HEADINGS, 1))
        edited += '补充密码 password=second-value'
        saved = self.save(edited, evidence_text=raw)
        self.assertIn('校订内容 1', saved['handoff_markdown'])
        self.assertNotIn('显示原格式', saved['handoff_markdown'])
        evidence = Path(saved['evidence_path']).read_text(encoding='utf-8')
        self.assertIn('显示原格式', evidence)
        self.assertIn('校订内容 1', evidence)
        for text in [evidence, saved['handoff_markdown'], saved['handoff_prompt']]:
            self.assertNotIn('first-value', text)
            self.assertNotIn('second-value', text)
        self.assertIn('[REDACTED]', saved['handoff_markdown'])

    def test_long_requirements_preserved_in_evidence(self):
        detail = '资料' * 17000 + '留下这一段' + '示例' * 5900
        raw = self.render(['制作报表', '严禁改动样本', detail, '尾部验收要求'], ['下一步核实小数精度。'])
        preview, evidence = build_memory(raw, '导出 V1')
        saved = self.save(raw)
        self.assertIn(detail, evidence)
        self.assertIn(detail, Path(saved['evidence_path']).read_text(encoding='utf-8'))
        for text in [preview, saved['handoff_markdown'], saved['handoff_prompt']]:
            for phrase in ['制作报表', '严禁改动样本', '尾部验收要求', '核实小数精度']:
                self.assertIn(phrase, text)
            self.assertNotIn('留下这一段', text)
        self.assertLess(len(saved['handoff_markdown']), 8000)
        self.assertLess(len(saved['handoff_prompt']), 2000)

    def test_delegated_explicit_correction_drops_superseded_value(self):
        saved = self.save(self.render(['[Codex 创建聊天时的委托输入]\n示例清单。导出 CSV。更正：把 CSV 改为 XLSX。只读。']))
        for text in (saved['handoff_markdown'], saved['handoff_prompt']):
            self.assertIn('导出 XLSX', text)
            self.assertNotIn('导出 CSV', text)
            self.assertNotIn('委托输入', text)
        self.assertIn('导出 CSV', Path(saved['evidence_path']).read_text(encoding='utf-8'))

    def test_prompt_rebuild_and_snapshot_integrity(self):
        saved = self.save(self.render(['核对输出'], ['选择离线方案。下一步检查输出路径。']))
        snapshot = Path(saved['snapshot_path']).read_bytes()
        text = snapshot.decode('utf-8')
        self.assertTrue(valid_document(text, self.task))
        self.assertFalse(valid_document('', self.task))
        self.assertFalse(valid_document(text, self.store.resolve('other')))
        self.assertFalse(valid_document(text.replace('## 3.', '## 4.'), self.task))
        self.assertEqual(hashlib.sha256(snapshot).hexdigest(), saved['snapshot_sha256'])
        self.assertEqual(evidence_digest(text), hashlib.sha256(Path(saved['evidence_path']).read_bytes()).hexdigest())
        self.assertEqual(snapshot, Path(saved['handoff_path']).read_bytes())
        prompt = saved['handoff_prompt']
        self.assertTrue(is_handoff_opening(prompt))
        self.assertTrue(is_handoff_opening('请先读取本地 \x60handoff.md\x60，再接手当前任务。\n任务标识：old'))
        self.assertIn('首轮不要调用任何工具', prompt)
        self.assertNotIn('请先读取本地', prompt)
        self.assertIn('核对输出', prompt)
        self.assertIn('检查输出路径', prompt)
        amended = self.store.finalize(self.task, '导出 V1', text + '\n补交完成结果。')
        self.assertNotEqual(saved['snapshot_sha256'], amended['snapshot_sha256'])
        self.assertEqual(self.store.prompt(self.task, '导出 V1', text), prompt)
        self.assertEqual(Path(saved['snapshot_path']).read_bytes(), snapshot)

    def test_reject_foreign_task_and_corrupted_evidence(self):
        text = self.save(self.render(['任务一']))['handoff_markdown']
        with self.assertRaises(ValueError):
            self.save(text.replace(self.task, self.store.resolve('unrelated')))
        detail = self.store.path(self.task).parent / 'evidence' / (evidence_digest(text) + '.md')
        detail.write_text('损坏', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.store.finalize(self.task, '导出 V1', text)
        self.assertEqual(self.store.path(self.task).read_text(encoding='utf-8'), text)

    def test_legacy_placeholders_and_stale_summary_do_not_override_current_next_step(self):
        legacy = self.render(['核实日结'], ['下一步核实订单号。'], summary='下一步做过期任务。')
        saved = self.save(legacy)
        self.assertIn('下一步核实订单号', self.store.previous_sections(self.task)[6])
        self.assertNotIn('过期任务', saved['handoff_markdown'])
        self.assertIn('过期任务', Path(saved['evidence_path']).read_text(encoding='utf-8'))
        self.assertNotIn('<!-- codex-source -->', saved['handoff_markdown'])
        self.assertEqual(re.findall(r'^## [1-6]\. (.+)$', saved['handoff_markdown'], re.M), list(HEADINGS))

    def test_completed_action_replaces_old_plan(self):
        self.save(self.render(['导出报表'], ['下一步运行回归测试。']))
        self.save(self.render(['按计划推进'], ['回归测试通过，尚未核查实际文件。']))
        current = self.store.previous_sections(self.task)
        self.assertNotIn('运行回归测试', current[6])
        self.assertIn('回归测试通过', current[5].split('### 待验证')[0])

    def test_supplement_applied_between_original_and_newer_updates(self):
        saved = self.save(self.render(['导出 CSV']))
        marker = '## 1. 当前任务与有效要求\n'
        note = ('### 来自原会话的最新补充（同一事项以此为准）\n> 用户补充：把 CSV 改为 TSV\n'
                '> 来源会话结果：编译通过。\n\n[本次补交的完整记录](evidence/test.md)\n\n')
        self.store.finalize(self.task, '导出 V1', saved['handoff_markdown'].replace(marker, marker + note))
        self.save(self.render(['把 TSV 改为 TXT']))
        current = self.store.previous_sections(self.task)
        self.assertIn('导出 TXT', current[1])
        self.assertNotIn('CSV', current[1])
        self.assertNotIn('编译通过', current[1])
        self.assertIn('编译通过', current[5])
        self.assertTrue(is_handoff_opening('原会话在交接后有补充。请确认。\n补交编号：abc'))
