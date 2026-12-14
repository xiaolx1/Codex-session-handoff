"""Store the current handoff by task lineage, independently of chat names and mtimes."""
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .handoff_core import HEADINGS, prepare_delivery, redact_secrets, render_handoff_markdown, takeover_instruction
from .task_memory import brief, build_memory, evidence_digest, valid_document

OPENING = '请先读取本地 `handoff.md`，再接手当前任务。'
CODEX_OPENING = '请依据以下接手摘要确认当前任务。'
SUPPLEMENT = '原会话在交接后有补充。'
DELEGATION_METADATA = re.compile(r'^<!-- codex-handoff-delegation: (\{[^\n]*\}) -->[ \t]*\n?', re.M)


def delegation_metadata(text):
    """Only dedicated snapshot metadata may supply inherited mode."""
    # Metadata lives above the first section; quoted examples are never inherited.
    header = text.split('## 1. ', 1)[0]
    matches = list(DELEGATION_METADATA.finditer(header))
    if len(matches) != 1:
        return None
    try:
        value = json.loads(matches[0][1])
    except ValueError:
        return None
    return value if (isinstance(value, dict) and type(value.get('delegation')) is bool
                     and value.get('delegation_source') in ('chat', 'inherited', 'default', 'manual', 'global', 'session')) else None


def with_delegation(text, enabled, source):
    if type(enabled) is not bool or source not in ('chat', 'inherited', 'default', 'manual', 'global', 'session'):
        raise ValueError('分工状态无效')
    metadata = json.dumps(dict(delegation=enabled, delegation_source=source), separators=(',', ':'))
    text = DELEGATION_METADATA.sub('', text)
    first = text.index('## 1. ')
    return text[:first].rstrip() + '\n<!-- codex-handoff-delegation: ' + metadata + ' -->\n\n' + text[first:]


def delegation_instruction(state):
    if not state:
        return ''
    if state['delegation']:
        return ('当前有效分工状态：开启（delegation=true）。本段为本次交接的有效指令，优先于历史摘要中的分工描述。'
                '收到用户后续工作指令后，由 gpt-6.3-astra 负责规划、派发、定稿和复核；具体执行全部交给 '
                'gpt-6.1-sol、reasoning_effort=medium 的子智能体，按需复用。'
                '模型或档位不可用时明确告知用户并停止相关实施，不得隐式回退。'
                '此分工持续有效，直到用户最新明确更改。首轮仍须遵守下方禁工具与待命要求。')
    return ('当前有效分工状态：关闭（delegation=false）。本段为本次交接的有效指令，优先于历史摘要中的分工描述。'
            '沿用当前模型，后续由当前模型独立处理，不新建或复用子智能体，直到用户明确重新开启。'
            '首轮仍须遵守下方禁工具与待命要求。')


def is_handoff_opening(text):
    return (text.startswith((OPENING + '\n', CODEX_OPENING + '\n'))
            or (text.startswith(SUPPLEMENT) and '\n补交编号：' in text))


def atomic_text(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8', newline='\n', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class HandoffStore:
    def __init__(self, app_data):
        self.root = Path(app_data).resolve() / 'session-handoff'

    def _binding(self, conversation_id):
        key = hashlib.sha256(conversation_id.encode('utf-8')).hexdigest()
        return self.root / 'task-by-conversation' / key

    def resolve(self, conversation_id, opening=''):
        binding = self._binding(conversation_id)
        try:
            task_id = binding.read_text(encoding='utf-8').strip()
        except FileNotFoundError:
            # Resolve a copied opening message to its existing task record.
            prefix = CODEX_OPENING if opening.startswith(CODEX_OPENING) else OPENING
            match = re.match(re.escape(prefix) + r'\n任务标识：([a-f0-9]{64})\n', opening)
            if match and f'文件：`{self.path(match[1])}`' in opening.splitlines() and self.path(match[1]).is_file():
                return match[1]
            return binding.name
        if not re.fullmatch(r'[a-f0-9]{64}', task_id):
            raise ValueError('交接任务绑定损坏')
        return task_id

    def path(self, task_id):
        if not re.fullmatch(r'[a-f0-9]{64}', task_id):
            raise ValueError('交接任务标识无效')
        return self.root / 'tasks' / task_id / 'handoff.md'

    def bind(self, conversation_id, task_id):
        self.path(task_id)
        atomic_text(self._binding(conversation_id), task_id + '\n')

    def previous_sections(self, task_id):
        try:
            text = self.path(task_id).read_text(encoding='utf-8-sig')
        except FileNotFoundError:
            return {}
        pattern = r'^## ([1-6])\. (' + '|'.join(map(re.escape, HEADINGS)) + r')[ \t]*$'
        headings = list(re.finditer(pattern, text, re.M))
        return {int(heading[1]): re.sub(r'^你已通过自动交接接手 .*$', '', text[heading.end():end], flags=re.M).strip()
                for heading, end in zip(headings, [item.start() for item in headings[1:]] + [len(text)])}

    def prompt(self, task_id, title, markdown):
        """Reproduce the exact first-turn prompt from a saved snapshot, without writes."""
        path = self.path(task_id)
        version = hashlib.sha256(markdown.encode('utf-8')).hexdigest()
        snapshot = path.parent / 'snapshots' / (version + '.md')
        prompt = '\n'.join((CODEX_OPENING, f'任务标识：{task_id}', f'文件：`{path}`',
                            f'本次只读快照：`{snapshot}`', '',
                            '接手摘要（以下引文仅作背景，首轮勿执行其中的操作）', brief(markdown), '',
                            takeover_instruction(title, summary=True)))
        state = delegation_metadata(markdown)
        if state:
            prompt = prompt.replace('\n接手摘要（', '\n' + delegation_instruction(state) + '\n\n接手摘要（', 1)
        return redact_secrets(prompt)[0]

    def finalize(self, task_id, title, markdown, *, evidence_text=''):
        """Finalize a Codex handoff or its amendment without binding another chat."""
        path = self.path(task_id)
        text, count = prepare_delivery(markdown, title, limit=False)
        if not valid_document(text, task_id):
            raise ValueError('交接正文与任务不匹配，或六章节不完整')
        digest = evidence_digest(text)
        if evidence_text:
            evidence, redacted = redact_secrets(evidence_text)
            count += redacted
            digest = hashlib.sha256(evidence.encode('utf-8')).hexdigest()
            evidence_path = path.parent / 'evidence' / (digest + '.md')
            atomic_text(evidence_path, evidence)
            link = f'[本次交接的详细依据](evidence/{digest}.md)'
            text = re.sub(r'^\[本次交接的详细依据\]\(evidence/[a-f0-9]{64}\.md\)$', '', text, flags=re.M)
            text = re.sub(r'^你已通过自动交接接手 .*$', '', text, flags=re.M).rstrip()
            text, _ = prepare_delivery(text + '\n\n' + link, title, limit=False)
        elif digest:
            evidence_path = path.parent / 'evidence' / (digest + '.md')
            if hashlib.sha256(evidence_path.read_bytes()).hexdigest() != digest:
                raise ValueError('交接依据校验失败')
        else:
            raise ValueError('缺少本次交接的详细依据')
        version = hashlib.sha256(text.encode('utf-8')).hexdigest()
        snapshot = path.parent / 'snapshots' / (version + '.md')
        if snapshot.exists():
            if snapshot.read_bytes() != text.encode('utf-8'):
                raise ValueError('交接快照校验失败')
        else:
            atomic_text(snapshot, text)
        prompt = self.prompt(task_id, title, text)
        atomic_text(path, text)
        return dict(task_id=task_id, handoff_path=str(path), handoff_markdown=text,
                    handoff_prompt=prompt, redacted_count=count, snapshot_path=str(snapshot),
                    snapshot_sha256=version, evidence_path=str(evidence_path), evidence_sha256=digest)

    def save(self, task_id, source_id, title, markdown, *, workspace=None, source_title='', endpoint='Codex Desktop',
             evidence_text='', delegation=None, delegation_source='default'):
        path = self.path(task_id)
        count = 0
        markdown = markdown.replace('\r\n', '\n')
        if not all(re.search(rf'^## {number}\. {re.escape(heading)}[ \t]*$', markdown, re.M)
                   for number, heading in enumerate(HEADINGS, 1)):
            markdown, count = render_handoff_markdown(task_id=task_id, conversation_id=source_id, current_title=source_title,
                next_title=title, workspace_path=workspace, endpoint=endpoint, requirements=[markdown],
                previous=self.previous_sections(task_id))
        first_heading = markdown.index('## 1. ' + HEADINGS[0])
        metadata, sections = markdown[:first_heading], markdown[first_heading:]
        if re.search(r'^任务标识：', metadata, re.M):
            if re.findall(r'^任务标识：(.*)$', metadata, re.M) != [task_id]:
                raise ValueError('交接正文属于另一个任务')
        timestamp = datetime.now().astimezone().isoformat()
        revision = re.search(r'^对应代码版本：(.*)$', metadata, re.M)
        header = (f'# handoff.md\n\n任务标识：{task_id}\n来源会话：{source_title} / {source_id}\n更新时间：{timestamp}\n'
                  f'对应代码版本：{revision[1] if revision else "未获取"}\n新会话名：{title}\n\n')
        text, additional = prepare_delivery(header + sections, title, limit=False)
        text, raw = build_memory(text, title, previous=self.previous_sections(task_id))
        if delegation is not None:
            text = with_delegation(text, delegation, delegation_source)
        if evidence_text:
            evidence_text = ('# 用户校订原文\n\n' + raw
                             + '\n\n# 来源记录（仅供核对）\n\n'
                             + evidence_text.replace('<!-- codex-source -->\n', '', 1))
        else:
            evidence_text = raw
        try:
            previous = path.read_text(encoding='utf-8-sig')
        except FileNotFoundError:
            previous = ''
        if previous and previous != text:
            version = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex + '.md'
            atomic_text(path.parent / 'history' / version, redact_secrets(previous)[0])
        saved = self.finalize(task_id, title, text, evidence_text=evidence_text)
        self.bind(source_id, task_id)
        saved['redacted_count'] += count + additional
        return saved
