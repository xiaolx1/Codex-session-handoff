"""UserPromptSubmit: read current choice; never log prompt or call external services."""
import json
import sys
from pathlib import Path

# run_path under -I does not add the script's directory. Use only our own bin.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import delegation
from delegation import preferences

LIMIT = 1024 * 1024


def rule(enabled):
    common = ('用户当次明确要求优先；不得更换用户当前主模型，不得自行发消息或绕过信任。'
              '交接开场首轮和补交的禁工具、确认及待命要求优先；子代理不得递归派发。')
    if enabled:
        return ('用户本会话日常分工选择：开启。当前主模型负责规划和复核（Astra 沿用此职责）；'
                '具体执行交给 gpt-6.1-sol 子代理，reasoning_effort=medium，可按需复用。'
                '模型或档位不可用时明确告知用户，不隐式回退。' + common)
    return ('用户本会话日常分工选择：关闭。由当前主模型独立工作，不派发或复用子代理。' + common)


def response(event):
    if not isinstance(event, dict) or event.get('hook_event_name') != 'UserPromptSubmit':
        return None
    if event.get('is_subagent') or event.get('parent_session_id') or event.get('agent_type') not in (None, '', 'main'):
        return None
    session = event.get('session_id')
    prompt = event.get('prompt')
    if preferences._session_path(session) is None or not isinstance(prompt, str):
        return None
    try:
        preferences.observe_hook()
    except (OSError, ValueError):
        pass
    opening = delegation.opening_state(prompt)
    if opening is not None:
        preferences.remember(session, opening, 'inherited')
        return None
    if prompt.startswith(('请依据以下接手摘要确认当前任务。', '请先读取本地 `handoff.md`', '原会话在交接后有补充。')):
        return None
    standing = delegation.explicit_intent(prompt)
    if standing is not None:
        preferences.remember(session, standing, 'chat')
    state = preferences.session_state(session)
    current = delegation.explicit_intent(prompt, include_once=True)
    if state is None and current is None:
        return None
    enabled = current if current is not None else state['delegation']
    return {'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': rule(enabled)}}


def main():
    try:
        raw = sys.stdin.buffer.read(LIMIT + 1)
        if len(raw) > LIMIT:
            return 0
        output = response(json.loads(raw.decode('utf-8')))
        if output:
            print(json.dumps(output, ensure_ascii=True), flush=True)
    except Exception:
        # An optional preference must never prevent a user from chatting.
        print('Daily delegation preference unavailable; continuing without added context.', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
