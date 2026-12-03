"""Store the current handoff by task lineage, independently of chat names and mtimes."""
import hashlib
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .handoff_core import HEADINGS, prepare_delivery, render_handoff_markdown, takeover_instruction

OPENING = '请先读取本地 `handoff.md`，再接手当前任务。'


def is_handoff_opening(text):
    return text.startswith(OPENING + '\n')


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
            match = re.match(re.escape(OPENING) + r'\n任务标识：([a-f0-9]{64})\n', opening)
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

    def save(self, task_id, source_id, title, markdown, *, workspace=None, source_title='', endpoint=''):
        path = self.path(task_id)
        count = 0
        if not all(re.search(rf'^## {number}\. {re.escape(heading)}[ \t]*$', markdown, re.M)
                   for number, heading in enumerate(HEADINGS, 1)):
            markdown, count = render_handoff_markdown(task_id=task_id, conversation_id=source_id, current_title=source_title,
                next_title=title, workspace_path=workspace, endpoint=endpoint, requirements=[markdown],
                previous=self.previous_sections(task_id))
        first_heading = markdown.index('## 1. ' + HEADINGS[0])
        metadata, sections = markdown[:first_heading], markdown[first_heading:]
        timestamp = datetime.now().astimezone().isoformat()
        revision = re.search(r'^对应代码版本：(.*)$', metadata, re.M)
        header = (f'# handoff.md\n\n任务标识：{task_id}\n来源会话：{source_title} / {source_id}\n更新时间：{timestamp}\n'
                  f'对应代码版本：{revision[1] if revision else "未获取"}\n新会话名：{title}\n\n')
        text, additional = prepare_delivery(header + sections, title, limit=False)
        try:
            previous = path.read_text(encoding='utf-8-sig')
        except FileNotFoundError:
            previous = ''
        if previous and previous != text:
            version = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex + '.md'
            atomic_text(path.parent / 'history' / version, previous)
        atomic_text(path, text)
        self.bind(source_id, task_id)
        return {'task_id': task_id, 'handoff_path': str(path), 'handoff_markdown': text, 'redacted_count': count + additional,
                'handoff_prompt': '\n'.join((OPENING, f'任务标识：{task_id}', f'文件：`{path}`',
                    '完整任务背景、要求、进度与下一步已保存在上述 handoff.md；收到用户后续指令并推进时，先读取并更新同一个文件中的进度、验证和下一步。',
                    takeover_instruction(title)))}
