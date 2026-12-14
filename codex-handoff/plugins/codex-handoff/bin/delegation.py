"""Read standing delegation preferences from native owner messages only."""
import hashlib
import json
import re
import threading
from pathlib import Path

ASTRA = 'gpt-6.3-astra'
SOL = 'gpt-6.1-sol'
_CACHE = {}
_LOCK = threading.Lock()


def explicit_intent(text):
    """Return the last unconditional standing owner instruction, or None."""
    if not isinstance(text, str) or text.startswith(('请依据以下接手摘要确认当前任务。', '请先读取本地 `handoff.md`', '原会话在交接后有补充。')):
        return None
    text = re.sub(r'```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)', '', text, flags=re.S)
    text = re.sub(r'<(INSTRUCTIONS|environment_context|CONTEXT_SUMMARY|attachment|file|quote|untrusted_text)\b[^>]*>.*?</\1>', '', text, flags=re.S | re.I)
    # IDE/image envelopes place the owner's request after context and attachments.
    request = re.search(r'^#{1,6}\s*(?:My request(?: for Codex)?|我的请求|用户请求)\s*[:：]?\s*$', text, re.M | re.I)
    if request:
        text = text[request.end():]
    agents = re.search(r'^#{1,6}\s*AGENTS\.md\b[^\n]*', text, re.M | re.I)
    if agents:
        text = text[:agents.start()]
    text = re.sub(r'`[^`\n]*`|“[^”]*”|‘[^’]*’|「[^」]*」|『[^』]*』|"[^"\n]*"|\x27[^\x27\n]*\x27', '', text)
    result = None
    quoted = False
    for line in text.splitlines():
        if not line.strip():
            quoted = False
            continue
        if re.search(r'(?:之前|历史|原来|以下|这段).{0,12}(?:提示词|原话|引文|引用)|(?:提示词|示例|原话|引文)[：:]\s*$', line):
            quoted = True
        if quoted or line.startswith(('    ', '\t')) or line.lstrip().startswith(('>', '# AGENTS', '附件', '示例', '例如', '历史', '原话', '引用', '提示词')):
            continue
        for clause in re.split(r'[。；;！!\n]', line):
            clause = clause.strip()
            if not clause or re.search(r'[?？]|是否|能否|可否|要不要|如何|怎么|什么|能不能|可不可以|可以不可以|吗\s*$|如果|假如|若是|当.+时|一旦|仅本次|只在本次|这一次|这次|这轮|本轮|一次性|本次.{0,6}(?:使用|派|让)|功能|按钮|支持|描述|示例|举例|提示词|AGENTS', clause, re.I):
                continue
            matches = []
            off = r'(?:关闭|停用|暂停|停止|禁用|取消|不要再|不要|不再)(?:使用|新建或复用|新建|复用)?\s*(?:分工|子智能体(?:派发|分工|协作)?|多智能体(?:派发|分工|协作)?|派发子智能体)|(?:之后|后续|以后|接下来)?\s*(?:由)?当前模型(?:独立处理|独立完成|独立执行)|不(?:新建或复用|新建|复用)子智能体|只用当前模型|先别开(?:启)?(?:分工|子智能体)'
            on = r'(?:开启|启用|恢复|重新开启|打开)(?:使用)?\s*(?:分工|子智能体(?:派发|分工|协作)?|多智能体(?:派发|分工|协作)?|派发子智能体)'
            for match in re.finditer(off, clause, re.I):
                if not re.search(r'(?:不要|别|不必|不|没有|未)$', clause[:match.start()]):
                    matches.append((match.start(), False))
            for match in re.finditer(on, clause, re.I):
                if not re.search(r'直到.{0,12}$|等我.{0,12}$|除非.{0,12}$|(?:不要|别|无需|不必|不能|不|没有|未)$', clause[:match.start()]):
                    matches.append((match.start(), True))
            compact = re.sub(r'\s+', '', clause).lower()
            planner = re.search(r'astra.{0,35}(?:规划|方案)', compact)
            executor = re.search(r'(?:sol|so|gpt-?6\.1-?sol|so6\.1)(?:6\.1)?(?:中档|medium).{0,25}(?:子智能体)?(?:执行|实施)|(?:执行|实施).{0,25}(?:sol|so)(?:6\.1)?(?:中档|medium)', compact)
            if planner and executor and re.search(r'review|复核|审核|派活', compact) and not re.search(r'不让|不要让|不由|不是|不要派|不交给', compact):
                matches.append((max(planner.start(), executor.start()), True))
            if matches:
                result = sorted(matches, key=lambda item: item[0])[-1][1]
    return result


def _native(record):
    payload = record.get('payload')
    if not isinstance(payload, dict):
        return None, None
    if record.get('type') == 'response_item' and payload.get('type') == 'message' and payload.get('role') == 'user':
        content = payload.get('content', [])
        if isinstance(content, list):
            return 'native', '\n'.join(p.get('text', '') for p in content if isinstance(p, dict) and p.get('type') == 'input_text' and isinstance(p.get('text'), str))
    if record.get('type') == 'event_msg' and payload.get('type') == 'user_message':
        return 'legacy', payload.get('message')
    if record.get('type') == 'event_msg' and payload.get('type') == 'item_completed':
        item = payload.get('item')
        if isinstance(item, dict) and str(item.get('type', '')).replace('_', '').lower() == 'usermessage':
            content = item.get('content', item.get('message', ''))
            if isinstance(content, list):
                content = '\n'.join(p.get('text', '') for p in content if isinstance(p, dict) and p.get('type') in ('text', 'input_text') and isinstance(p.get('text'), str))
            return 'legacy', content
    return None, None


def rollout_intent(path):
    """Unchanged logs need only stat; appended complete records are read once."""
    path = Path(path)
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path.resolve())
    signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)
    with _LOCK:
        cached = _CACHE.get(key)
        if cached and cached['signature'] == signature:
            return cached['intent']
        append = cached and signature[:2] == cached['signature'][:2] and stat.st_size > cached['signature'][2]
        state = dict(cached) if append else dict(offset=0, intent=None, inherited=None)
        try:
            with path.open('rb') as stream:
                if append and state.get('boundary') != _boundary(stream, state['offset']):
                    state = dict(offset=0, intent=None, inherited=None)
                stream.seek(state['offset'])
                while True:
                    offset = stream.tell()
                    line = stream.readline()
                    if not line or not line.endswith(b'\n'):
                        state['offset'] = offset
                        break
                    state['offset'] = stream.tell()
                    try:
                        record = json.loads(line)
                        kind, text = _native(record) if isinstance(record, dict) else (None, None)
                    except (ValueError, UnicodeError):
                        continue
                    inherited = opening_state(text)
                    if kind and inherited is not None:
                        state['inherited'] = inherited
                    intent = explicit_intent(text)
                    if kind and intent is not None:
                        state['intent'] = intent
                state['boundary'] = _boundary(stream, state['offset'])
        except OSError:
            return None
        state['signature'] = signature
        if len(_CACHE) >= 128 and key not in _CACHE:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = state
        return state['intent']


def _boundary(stream, offset):
    stream.seek(0)
    head = stream.read(min(offset, 4096))
    start = max(len(head), offset - 4096)
    stream.seek(start)
    return hashlib.sha256(head + stream.read(offset - start)).hexdigest()


def opening_state(text):
    if not isinstance(text, str):
        return None
    if text.startswith('原会话在交接后有补充。') and re.search(r'^补交编号：[a-f0-9]{64}-\d+$', text, re.M):
        prefix = text.split('### 来自原会话的最新补充', 1)
        if len(prefix) == 2:
            matches = re.findall(r'^当前有效分工状态：(开启（delegation=true）|关闭（delegation=false）)。', prefix[0], re.M)
            return matches[0].startswith('开启') if len(matches) == 1 else None
    if not text.startswith('请依据以下接手摘要确认当前任务。\n任务标识：'):
        return None
    prefix = text.split('接手摘要（以下引文仅作背景，首轮勿执行其中的操作）', 1)
    if len(prefix) != 2 or not re.search(r'^任务标识：[a-f0-9]{64}$', prefix[0], re.M):
        return None
    matches = re.findall(r'^当前有效分工状态：(开启（delegation=true）|关闭（delegation=false）)。', prefix[0], re.M)
    return matches[0].startswith('开启') if len(matches) == 1 else None


def resolve(path, inherited=None, manual=None):
    if manual is not None:
        if type(manual) is not bool:
            raise ValueError('delegation 必须是 boolean')
        return dict(delegation=manual, delegation_source='manual')
    intent = rollout_intent(path)
    if intent is not None:
        return dict(delegation=intent, delegation_source='chat')
    with _LOCK:
        state = _CACHE.get(str(Path(path).resolve()), {})
        inherited = state.get('inherited', inherited)
    if type(inherited) is bool:
        return dict(delegation=inherited, delegation_source='inherited')
    return dict(delegation=False, delegation_source='default')
