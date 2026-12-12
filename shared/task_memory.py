"""Reduce generated Codex handoffs locally, retaining the redacted evidence separately."""
import re

from .handoff_core import HEADINGS, prepare_delivery, redact_secrets

_HEADING = re.compile(r'^## ([1-6])\. (.*?)[ \t]*$', re.M)
_EVIDENCE = re.compile(r'^\[本次交接的详细依据\]\(evidence/([a-f0-9]{64})\.md\)$', re.M)
_SUPPLEMENT = re.compile(r'(?m)^### 来自原会话的最新补充.*\n((?:> .*\n)+)\n\[本次补交的完整记录\].*$')
_CHANGE = re.compile(r'改为|改成|改用|换成|替换为|调整为|替换成|更正为|切换到|更换为')
_CANCEL = re.compile(r'取消|撤销|撤回|作废|去掉|移除|不用再|不再|放弃|不要再')
_PAUSE = re.compile(r'暂停|先停|暂缓|先别|等我通知')
_RESUME = re.compile(r'恢复执行|继续执行|解除暂停|可以继续|继续推进|^继续$')
_IMPORTANT = re.compile(r'必须|禁止|要求|红线|验收|只读|不能|不要|不得|严禁|绝不|仅限|保留|约束')
_DECISION = re.compile(r'采用|决定|确定用|已选|改用|方案|排除|失败|踩坑|原因|无法|超时|回滚|修复|解决|阻塞')
_CHECK = re.compile(r'测试|验证|编译|检查|回归|验收|\b(?:pytest|unittest|passed|failed|tests?)\b', re.I)
_RESULT = re.compile(r'通过|完成|成功|失败|报错|错误|已跑|已执行|已测|已验|\b(?:passed|failed|OK|exit code)\b', re.I)
_TODO = re.compile(r'待[测验查]|待执行|未[测验跑做]|未执行|尚未|没[有跑做]|下一步|接下来|计划|准备|打算|稍后|将要|将会|预计|我会|需要|拟[做执行]|会运行')
_NEXT = re.compile(r'下一步|接下来|待办|接着|然后再|第一步|后续需|尚需|先核对|待处理|下一项')
_BUDGETS = (2400, 1150, 900, 1250, 800, 650)


def _parse(text):
    headings = list(_HEADING.finditer(text))
    if [(h[1], h[2]) for h in headings] != [(str(i), name) for i, name in enumerate(HEADINGS, 1)]:
        raise ValueError('交接正文必须包含按顺序排列的六个标准章节')
    metadata = text[:headings[0].start()]
    parts = [text[h.end():end].strip() for h, end in zip(headings, [h.start() for h in headings[1:]] + [len(text)])]
    parts[-1] = re.sub(r'^你已通过自动交接接手 .*$', '', parts[-1], flags=re.M).strip()
    return metadata, parts


def valid_document(markdown, task_id):
    """An empty, mixed-up or structurally incomplete document cannot authorize archival."""
    if not isinstance(markdown, str) or not task_id:
        return False
    try:
        meta, parts = _parse(markdown)
    except ValueError:
        return False
    return re.findall(r'^任务标识：(.*)$', meta, re.M) == [task_id] and all(parts)


def evidence_digest(text):
    match = _EVIDENCE.search(text)
    return match[1] if match else ''


def _clip(text, limit):
    if len(text) <= limit:
        return text
    marker = ' …〔详见依据〕… '
    room = limit - len(marker)
    return text[:room // 2].rstrip() + marker + text[-(room - room // 2):].lstrip()


def _sentences(text):
    for line in text.splitlines():
        line = line.lstrip('> \t').removeprefix('- ').strip()
        if not line or line.startswith(('### ', '<!--', '\x60\x60\x60', '[本次交接的详细依据]')):
            continue
        if _HEADING.fullmatch(line):
            line = '> ' + line
        for part in re.split(r'(?<=[。；！？])|[，,](?=\s*(?:严禁|禁止|必须|不得|不要|暂停|仅限|只读|尚未|待验证|接下来|下一步))', line):
            if part.strip():
                yield part.strip()


def _select(items, limit):
    """Keep the goal, hard constraints, corrections and latest evidence in order."""
    items = list(dict.fromkeys(x.strip() for x in items if x.strip()))
    if sum(len(item) + 1 for item in items) <= limit + 1:
        return '\n'.join(items)
    if len(items) == 1:
        return _clip(items[0], limit)
    selected = {}

    def priority(i):
        if i == len(items) - 1:
            return 4
        if i == 0:
            return 3
        return 2 if any(p.search(items[i]) for p in (_IMPORTANT, _CHANGE, _CANCEL, _PAUSE)) else 1

    room = limit
    for i in sorted(range(len(items)), key=lambda i: (priority(i), i), reverse=True):
        if room < 40:
            break
        entry = _clip(items[i], min(room, limit // min(4, len(items))))
        selected[i] = entry
        room -= len(entry) + 1
    return '\n'.join(selected[i] for i in sorted(selected))


def _effective(lines):
    """Apply explicit amendments narrowly, keeping unrelated restrictions."""
    active = {}
    for raw in lines:
        statement = raw.strip(' \t。；，')
        if not statement or statement.startswith(('以用户明确的目标、范围和验收要求为准', '沿用已确认的任务范围',
                                                   '[Codex 创建聊天时的委托输入]')):
            continue
        change = _CHANGE.search(statement)
        cancel = _CANCEL.search(statement)
        if _RESUME.search(statement):
            active = {s: None for s in active if not _PAUSE.search(s)}
        if change:
            subject = re.sub(r'^(?:更正[：:]|修订[：:]|修改[：:]|请|把|将|之前的|原来的|现在|改一下|\s)+',
                             '', statement[:change.start()]).strip()
            replacement = statement[change.end():].strip()
            for old in reversed(active):
                if subject and subject.casefold() in old.casefold():
                    if _IMPORTANT.search(old) and not re.fullmatch(r'[\w.-]+', subject, re.ASCII):
                        continue
                    if re.fullmatch(r'[\w.-]+', subject, re.ASCII):
                        statement = re.sub(re.escape(subject), lambda _: replacement, old, flags=re.I)
                    del active[old]
                    break
                if not subject and re.fullmatch(r'[\w.-]+', replacement, re.ASCII) and re.search(
                        r'(?:格式|导出|输出|使用|采用|选择|改为|改用|改成)\s*[\w.-]+$', old, re.ASCII):
                    statement = re.sub(r'[\w.-]+$', lambda _: replacement, old, flags=re.ASCII)
                    del active[old]
                    break
        elif cancel:
            subject = statement[cancel.end():].strip() or statement[:cancel.start()].strip()
            if len(subject) >= 2:
                active = {s: None for s in active if subject.casefold() not in s.casefold()}
        active[statement] = None
    return list(active)


def _done(step, results):
    # Only resolve a named action with an explicit matching success report.
    name = re.sub(r'^(?:我|下一步|接下来|会|将|先|再|开始|运行|执行|做|进行|[：:\s])+', '', step).strip(' 。；')
    return len(name) >= 2 and any(name in s and re.search(r'通过|成功|完成|passed', s, re.I)
                                  and not re.search(r'未|失败|没有|不通过', s) for s in results)


def _resolved_wait(statement, results):
    # Remove only a named wait with an explicit matching resolution.
    wait = re.fullmatch(r'(?:旧|原)?阻塞[：:]\s*等待(.+?)[。；]?', statement.strip())
    if not wait:
        return False
    topic = wait[1].strip()
    return bool(topic) and any(re.search(re.escape(topic) + r'(?:问题)?已(?:修复|解决|就绪|完成)', s)
                               and not _TODO.search(s) for s in results)


def _facts(parts, previous):
    requirements, progress, decisions, environment, verification, next_action = parts
    body, _, rules = requirements.partition('### 必读规则来源')
    # Late updates are prepended for the recipient. Apply them in chronological
    # order here, before requirements from the new conversation.
    supplements = _SUPPLEMENT.findall(body)
    prior_body, _, additions = _SUPPLEMENT.sub('', body).partition('### 本会话的用户要求与更正')
    amendments, late_results = [], []
    for block in reversed(supplements):
        dest = amendments
        for line in block.splitlines():
            value = line.removeprefix('> ')
            if value.startswith('来源会话结果：'):
                dest = late_results
            elif value.startswith('用户补充：'):
                dest = amendments
            dest.append(value.removeprefix('来源会话结果：').removeprefix('用户补充：'))
    all_requirements = '\n'.join([prior_body, *amendments, additions])
    active = _effective(_sentences(all_requirements.replace('同一事项以较新的明确修订为准。', '')))
    rules = _clip(rules.strip(), 470)
    task = _select(active, _BUDGETS[0] - len(rules) - 32) or '沿用已确认的任务范围。'
    if rules:
        task += '\n\n### 必读规则来源\n' + rules

    # A planned check must never count as a reported result.
    summary, separator, recent = progress.partition('### 最近对话\n')
    lines = late_results + list(_sentences(recent if separator and recent.strip() else summary))
    status = _select(lines[-10:], _BUDGETS[1]) or previous.get(2) or '暂无进度结论。'
    if decisions.startswith(('核对最新进度中的当前方案、选择理由', '尚无明确决定或失败记录')):
        decisions = ''
    facts = [line for line in decisions.splitlines() if not _resolved_wait(line, lines)]
    facts.extend(s for s in lines if _DECISION.search(s) and not _TODO.search(s))
    decision_text = _select(facts, _BUDGETS[2]) or '尚无明确决定或失败记录。'

    results, pending = [], []
    check_lines = lines
    if verification.startswith('### 来源会话报告的检查'):
        # 1.3.x put future plans and executed checks under the same heading.
        check_lines = list(_sentences(verification)) + lines
        verification = ''
    for s in check_lines:
        if _CHECK.search(s):
            if _TODO.search(s):
                pending.append(s)
            elif _RESULT.search(s):
                results.append(s)
    if results:
        checks = ['### 来源会话报告的结果\n' + _select(results, 480)]
    elif verification and not verification.startswith('插件采集了工作区'):
        checks = [verification]
    else:
        checks = ['尚无明确的验证结果。']
    pending = [s for s in pending if not _done(s, results)]
    if pending:
        checks.append('### 待验证\n' + _select(pending, 260))

    pause = next((s for s in reversed(active) if _PAUSE.search(s)), '')
    explicit = next((s for s in reversed(lines) if _NEXT.search(s)), '')
    if active and _NEXT.search(active[-1]):
        explicit = active[-1]
    prior = _EVIDENCE.sub('', next_action).strip()
    if _done(explicit, results):
        explicit = ''
    if prior.startswith(('核对当前任务的最新要求以及尚未验证的事项', '等待用户指定下一步', '遵守用户的暂停要求')) or _done(prior, results):
        prior = ''
    if pause and not _RESUME.search(pause):
        action = '遵守用户的暂停要求。' + pause
    else:
        action = explicit or prior or (pending[-1] if pending else '等待用户指定下一步。')
    return [task, status, decision_text, environment, '\n\n'.join(checks), action]


def build_memory(markdown, title, *, previous=None):
    """Build the working copy and retain the entire redacted source as evidence."""
    source, _ = prepare_delivery(markdown.replace('\r\n', '\n'), title, limit=False)
    meta, parts = _parse(source)
    if parts[0].startswith('<!-- codex-source -->'):
        parts = _facts(parts, previous or {})
    # Explicit edits to a six-part handoff take precedence over generated content.
    if not all(parts):
        raise ValueError('请补齐交接文档的空章节后继续')
    sections = []
    for i, (heading, section, budget) in enumerate(zip(HEADINGS, parts, _BUDGETS), 1):
        section = _EVIDENCE.sub('', section).strip()
        if i == 4 and len(section) > budget and '### Git 与工作树' in section:
            rules, git = section.split('### Git 与工作树', 1)
            section = _clip(rules.strip(), 710) + '\n\n### Git 与工作树\n' + _clip(git.strip(), 510)
        sections.append(f'## {i}. {heading}\n' + _clip(section, budget))
    document = meta.rstrip() + '\n\n' + '\n\n'.join(sections)
    return prepare_delivery(document, title, limit=False)[0], source.replace('<!-- codex-source -->\n', '', 1)


def brief(markdown):
    """Keep the first-turn message short and quote task details as historical data."""
    _, parts = _parse(markdown)
    labels = ('目标与约束', '停止位置', '决定与失败', '验证', '下一步')
    snippets = []
    for label, i, budget in zip(labels, (0, 1, 2, 4, 5), (340, 210, 130, 120, 170)):
        body = parts[i].partition('### 必读规则来源')[0]
        if i == 5:
            body = body.partition('\n### ')[0]
        if i == 4:
            body = body.replace('### 待验证\n', '待验证：')
        content = _select(_sentences(body), budget).replace('\n', ' ')
        snippets.append(f'> {label}：{content}')
    return redact_secrets('\n'.join(snippets))[0]
