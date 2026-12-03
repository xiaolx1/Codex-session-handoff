"""Shared standard-library handoff core."""
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Iterable

HEADINGS = ('当前任务与有效要求', '当前进度与停止位置', '关键决定与失败记录', '必要环境与访问方式',
            '验证状态', '下一步与参考材料')


def compute_next_version_title(current_title: str, sibling_titles: Iterable[str]) -> tuple[str, str, int]:
    title = current_title.strip()
    base = re.sub(r'\s+[vV](\d+)$', '', title).strip() or '未命名会话'
    pattern = re.compile(rf'^{re.escape(base)}\s+[vV](\d+)$')
    versions = [int(m.group(1)) for t in [title, *sibling_titles] if (m := pattern.fullmatch(t.strip()))]
    version = max(versions, default=0) + 1
    return f'{base} V{version}', base, version


def redact_secrets(text: str) -> tuple[str, int]:
    count = 0
    def replace(match):
        nonlocal count
        count += 1
        return (match.groupdict().get('prefix') or '') + '[REDACTED]'
    patterns = [
        r'(?im)(?P<prefix>^[ \t]*(?:>[ \t]*)*(?:set-cookie|cookie)[ \t]*:[ \t]*)(?!\[REDACTED\])[^\r\n]+',
        r'-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----',
        r'(?i)(?P<prefix>\bBearer\s+)[A-Za-z0-9._~+/=-]+',
        r'\b(?:sk-(?:proj-)?[A-Za-z0-9_-]+|gh[po]_[A-Za-z0-9_]+|github_pat_[A-Za-z0-9_]+|AIza[A-Za-z0-9_-]+|(?:AKIA|ASIA)[A-Z0-9]+|xox[baprs]-[A-Za-z0-9-]+)\b',
        r'''(?ix)(?P<prefix>["']?\b(?:password|passwd|secret|api_key|apikey|access_token|refresh_token|csrf_token|token)\b["']?\s*[:=]\s*)(?!\[REDACTED\])(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;}\r\n]+)''',
    ]
    for pattern in patterns:
        text = re.sub(pattern, replace, text)
    return text, count


def collect_workspace_principles(workspace_path: str | None) -> str:
    parts = ['最短路径优先，方案过重先反馈']
    if workspace_path and Path(workspace_path).is_dir():
        for name in ('AGENTS.md',):
            try:
                parts.append(f'### {name}\n' + (Path(workspace_path) / name).read_text(encoding='utf-8')[:2500])
            except (OSError, UnicodeError):
                pass
    global_rules = Path.home() / '.codex/AGENTS.md'
    try:
        rules = global_rules.read_text(encoding='utf-8-sig')[:2500]
        if rules.strip() and not any(rules.strip() in part for part in parts):
            parts.append('### 全局 Codex AGENTS.md\n' + rules)
    except (OSError, UnicodeError):
        pass
    return '\n\n'.join(parts)


def collect_git_status(workspace_path: str | None) -> dict:
    result = {'is_git': False}
    if not workspace_path or not Path(workspace_path).is_dir():
        return result
    def git(*args):
        return subprocess.run(['git', '-C', workspace_path, *args], capture_output=True,
                              encoding='utf-8', errors='replace', timeout=5, check=True).stdout.rstrip('\n')
    try:
        result['root'] = git('rev-parse', '--show-toplevel')
        result['is_git'] = True
        result['branch'] = git('symbolic-ref', '--short', '-q', 'HEAD')
    except (OSError, subprocess.SubprocessError):
        if not result['is_git']: return result
        result['branch'] = '(detached HEAD)'
    try:
        result.update(head=git('rev-parse', '--short', 'HEAD'), commits=git('log', '-5', '--oneline'))
    except subprocess.SubprocessError:
        result.update(head='', commits='')
    try:
        result['worktrees'] = git('worktree', 'list', '--porcelain')
        result.update(staged=[], unstaged=[], untracked=[])
        for line in git('status', '--porcelain=v1').splitlines():
            if line.startswith('??'): result['untracked'].append(line[3:])
            else:
                if line[0] != ' ': result['staged'].append(line[3:])
                if line[1] != ' ': result['unstaged'].append(line[3:])
    except (OSError, subprocess.SubprocessError) as exc:
        result['error'] = type(exc).__name__
    return result


def render_handoff_markdown(*, current_title='', conversation_id='', next_title='', project_id='',
                            workspace_path=None, endpoint='Codex Desktop', summary='', artifacts=(),
                            turns=(), custom_note='', progress='', git_status=None,
                            trigger_type='regular', excluded_attempts='', health=None, task_id='',
                            requirements=(), previous=None) -> tuple[str, int]:
    health = health or {}
    previous = previous or {}
    git = git_status if git_status is not None else collect_git_status(workspace_path)
    baseline = '等待压后读数' if health.get('awaiting_post_compaction') else health.get('post_compaction_input_tokens')
    trigger = {'phase_close': '阶段收尾交接', 'early_stop': '提前止损交接',
               'post_compaction_high': '压后仍高建议交接', 'compaction_count': '累计压缩建议交接'}
    def quote(text):
        return '\n'.join('> ' + line for line in text.strip().splitlines())

    latest_requirements = requirements or [turn['text'] for turn in turns if turn['role'] == 'user']
    kept = previous.get(1, '')
    quoted_requirements = dict.fromkeys(quote(item) for item in latest_requirements if item.strip())
    additions = [item for item in quoted_requirements if item not in kept]
    task = [kept] if kept else ['以用户明确的目标、范围和验收要求为准。同一事项以较新的明确修订为准。']
    if additions:
        task.extend(['### 本会话的用户要求与更正', '\n\n'.join(additions)])
    if custom_note:
        task.extend(['### 当前补充要求', quote(custom_note)])
    rule_paths = [str(Path(workspace_path) / name) for name in ('AGENTS.md',)
                  if workspace_path and (Path(workspace_path) / name).is_file()]
    global_rules = Path.home() / '.codex/AGENTS.md'
    if global_rules.is_file():
        rule_paths.append(str(global_rules))
    if '### 必读规则来源' in task[0]:
        task[0] = re.sub(r'(?ms)^### 必读规则来源\n.*?(?=^### |\Z)', '', task[0]).rstrip()
    task.extend(['### 必读规则来源', '\n'.join('- ' + path for path in rule_paths) or '核对工作区内适用的规则文件。'])

    current_evidence = [quote(turn['text']) for turn in turns if turn['role'] == 'assistant'][-3:]
    if summary and not current_evidence:
        current_evidence.append('### 来源会话最近摘要\n' + quote(summary))
    current_progress = progress or ('\n\n'.join(current_evidence) if current_evidence else previous.get(2))
    decisions = ('### 已排除的方案、失败证据与下一步验证动作\n' + quote(excluded_attempts)
                 if excluded_attempts else previous.get(3))
    check_lines = [line.strip() for turn in turns if turn['role'] == 'assistant' for line in turn['text'].splitlines()
                   if re.search(r'测试|验证|编译|回归|\b(?:pytest|unittest|passed|failed)\b', line, re.I)]
    if check_lines:
        verification = ('### 来源会话报告的检查\n' + quote('\n'.join(check_lines[-12:]))
                        + '\n\n核对上述检查的时间、对应版本与未验证项。')
    else:
        verification = previous.get(5) or '插件采集了工作区和来源会话记录。需核对执行过的检查、时间、对应代码版本、结果和未验证项。'
    earlier_next = re.sub(r'\n*以提交号、文件路径及验证结论引用代码。$', '', previous.get(6, ''))
    next_step = (earlier_next if not latest_requirements and not current_evidence else '') or '核对当前任务的最新要求以及尚未验证的事项，确认停止位置后继续第一项未完成的工作。'
    references = '\n'.join('- ' + str(artifact) for artifact in artifacts)
    sections = (
        '\n\n'.join(filter(None, task)),
        current_progress or '来源会话没有明确的进度记录。核对已完成、进行中、阻塞及当前停止位置。',
        decisions or '核对最新进度中的当前方案、选择理由及仍适用的失败证据。',
        f'端类型：{endpoint}\n项目路径/ID：{workspace_path or "未提供"} / {project_id}\n'
        f'触发交接类型：{trigger.get(trigger_type, "常规交接")}\n'
        f'健康指标：当前输入 {health.get("current_input_tokens")}，压后首次读数 {baseline}，累计压缩 {health.get("compaction_count", 0)} 次\n\n'
        + quote(collect_workspace_principles(workspace_path)) + '\n\n### Git 与工作树\n'
        + '```json\n' + json.dumps(git, ensure_ascii=False, indent=2) + '\n```',
        verification,
        next_step + ('\n\n### 参考材料\n' + references if references else '')
        + '\n\n以提交号、文件路径及验证结论引用代码。',
    )
    top = (f'# handoff.md\n\n任务标识：{task_id or conversation_id}\n来源会话：{current_title} / {conversation_id}\n'
           f'更新时间：{datetime.now().astimezone().isoformat()}\n对应代码版本：{git.get("head") or "未获取"}\n新会话名：{next_title}')
    body = '\n\n'.join(f'## {number}. {heading}\n{section}' for number, (heading, section) in enumerate(zip(HEADINGS, sections), 1))
    return redact_secrets(top + '\n\n' + body + '\n\n' + takeover_instruction(next_title) + '\n')


def takeover_instruction(title):
    return (
        f'你已通过自动交接接手 {title}。'
        '首轮不要调用任何工具、不要读取外部文件、不要执行项目排查、测试或修改命令；'
        '请先用 5 行以内简明确认已接手并记住本地 handoff.md 路径，然后等待用户下一步指令。'
        '收到用户下一条正式指令后，再读取并按需更新本地 handoff.md。'
    )


def limit_document(markdown):
    units = len(markdown.encode('utf-16-le')) // 2
    if len(markdown) <= 18000 and units <= 30000:
        return markdown
    headings = list(re.finditer(r'^## ([1-6])\. .*$', markdown, re.M))
    sections = []
    cursor = 0
    for number in range(1, 7):
        while cursor < len(headings) and headings[cursor][1] != str(number):
            cursor += 1
        if cursor == len(headings):
            raise ValueError('交接文档过长且缺少完整六章节标题')
        sections.append(headings[cursor].start())
        cursor += 1
    ending = markdown.rstrip().splitlines()[-1]
    has_ending = ending.startswith('你已通过自动交接接手 ')
    end = markdown.rfind(ending) if has_ending else len(markdown)
    ending = ending if has_ending else takeover_instruction('')
    # Reserve the instruction and preserve short sections before allocating space to longer ones.
    document_limit = 15000 if units > 30000 else 18000
    limit = document_limit - len(ending) - 150
    if limit < 600:
        raise ValueError('新会话标题过长')
    chunks = [markdown[a:b].rstrip() for a, b in zip(sections, sections[1:] + [end])]
    allocation = [0] * len(chunks)
    for index in sorted(range(len(chunks)), key=lambda i: len(chunks[i])):
        capacity = limit // (len(chunks) - sum(n > 0 for n in allocation))
        allocation[index] = min(len(chunks[index]), capacity)
        limit -= allocation[index]
    for index, capacity in enumerate(allocation):
        chunk = chunks[index]
        if len(chunk) > capacity:
            chunk = chunk[:capacity] + '\n[本章节已截断]'
            if chunk.count('\x60\x60\x60') % 2:
                chunk += '\n\x60\x60\x60'
            chunks[index] = chunk
    return '\n\n'.join([*chunks, ending]) + '\n'


def prepare_delivery(markdown, title, *, limit=True):
    markdown = re.sub(r'^新会话名：.*$', lambda _: '新会话名：' + title, markdown, count=1, flags=re.M)
    markdown = re.sub(r'^你已通过自动交接接手 .*$', '', markdown, flags=re.M).rstrip()
    cleaned, count = redact_secrets(markdown + '\n\n' + takeover_instruction(title) + '\n')
    return (limit_document(cleaned) if limit else cleaned), count
