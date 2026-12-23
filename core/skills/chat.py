"""Talk and general knowledge: one answer from the model, no tools."""
from __future__ import annotations

import asyncio

from core.prompt_builder import FACTS, remembered
from core.response_sanitizer import strip_reasoning_artifacts
from core.turn import Reply

SYSTEM = ('你是 Kage，用户电脑上的桌面助手，性格友好、说话简洁。直接回答用户的问题或陪他聊天；'
          '这里只能说话，不能操作电脑或查资料：不要说你做了、正在做或要去做什么，要用户做的事就请他直接下指令。'
          '不知道就说不知道，不要编造。回答尽量控制在三句话以内，除非用户要详细解释。')
TURNS = 6


def messages(text: str, history: list[dict], known: str = '') -> list[dict]:
    recent = [m for m in history if m.get('role') in ('user', 'assistant')][-TURNS:]
    return ([{'role': 'system', 'content': SYSTEM}]
            + [{'role': m['role'], 'content': str(m['content'])[:400]} for m in recent]
            + [{'role': 'user', 'content': f'（你记得的事：\n{known}）\n{text}' if known else text}])


def _answer_only(on_text):
    """Pass the pieces on, unless the model starts with its own reasoning (that is cut out of the finished text)."""
    start, passing = '', None

    def piece(text: str) -> None:
        nonlocal start, passing
        if passing is None:
            start += text
            if len(start.strip()) < 9:
                return
            passing = not start.lstrip().lower().startswith(('<', 'thinking'))
            text = start
        if passing:
            on_text(text)
    return piece


async def run(turn, app) -> Reply | None:
    known = '\n'.join(f'- {remembered(m)}' for m in await asyncio.to_thread(app.memory.recall, turn.text, FACTS))
    extra = {'on_text': _answer_only(turn.on_text)} if turn.on_text else {}
    answer = await asyncio.to_thread(app.model.generate, messages=messages(turn.text, turn.history, known), tools=None,
                                     max_tokens=400, **extra)
    text = strip_reasoning_artifacts(getattr(answer, 'text', ''))
    if getattr(answer, 'error', None) or not text:
        return None
    return Reply(text, 'chat_direct')
